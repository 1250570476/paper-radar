#!/usr/bin/env python3
"""Collect recent papers from publisher journal pages without scholarly aggregators."""

from __future__ import annotations

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
JOURNALS_PATH = ROOT / "data" / "journals.json"
OUTPUT_PATH = ROOT / "data" / "papers.json"
BACKFILL_PATH = ROOT / "data" / "backfill.json"
CUTOFF = datetime.now(timezone.utc) - timedelta(days=190)
IMAGE_CUTOFF = datetime.now(timezone.utc) - timedelta(days=95)
HEADERS = {
    "User-Agent": "PaperRadar/1.0 (+https://github.com/1250570476/paper-radar; publisher-metadata index)",
    "Accept": "text/html,application/xhtml+xml,application/rss+xml,application/atom+xml,application/xml,text/xml",
}


def fetch(url: str, attempts: int = 3, timeout: int = 35) -> str:
    for attempt in range(attempts):
        try:
            request = Request(url, headers=HEADERS)
            with urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8", errors="replace")
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(2 ** attempt)
    return ""


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    for candidate in (value, value.replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)
        except ValueError:
            pass
    for pattern in ("%d %B %Y", "%d %b %Y", "%B %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        parsed = parsedate_to_datetime(value)
        return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def text_of(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def meta_content(soup: BeautifulSoup, names: tuple[str, ...]) -> str:
    for name in names:
        node = soup.find("meta", attrs={"name": name}) or soup.find("meta", attrs={"property": name})
        if node and node.get("content"):
            return " ".join(node["content"].split())
    return ""


def image_url_from_soup(soup: BeautifulSoup, base_url: str) -> str:
    image = meta_content(soup, (
        "citation_graphical_abstract",
        "citation_image",
        "og:image:secure_url",
        "og:image",
        "twitter:image",
        "twitter:image:src",
    ))
    return normalize_image_url(urljoin(base_url, image)) if image else ""


def normalize_image_url(value: str) -> str:
    """Avoid mixed-content failures when an official feed still emits HTTP links."""
    return re.sub(r"^http://", "https://", value.strip(), flags=re.I) if value else ""


def article_details(url: str) -> tuple[str, str, str]:
    try:
        soup = BeautifulSoup(fetch(url), "html.parser")
    except Exception:
        return "", "", ""
    abstract = meta_content(soup, ("description", "dc.description", "citation_abstract", "og:description"))
    doi = meta_content(soup, ("citation_doi", "dc.identifier"))
    if doi.lower().startswith("doi:"):
        doi = doi[4:].strip()
    return abstract, doi, image_url_from_soup(soup, url)


def article_image(url: str) -> str:
    """Fetch only publisher image metadata with a short, single-attempt timeout."""
    try:
        soup = BeautifulSoup(fetch(url, attempts=1, timeout=12), "html.parser")
        return image_url_from_soup(soup, url)
    except Exception:
        return ""


def enrich_recent_images(papers: list[dict], existing_images: dict[str, str]) -> None:
    """Cache official preview images for papers visible in the longest UI window."""
    pending: list[dict] = []
    for paper in papers:
        key = paper.get("doi") or paper.get("url") or paper.get("id")
        paper["image_url"] = paper.get("image_url") or existing_images.get(key, "")
        published = parse_date(paper.get("published"))
        if not paper.get("stale") and not paper["image_url"] and published and published >= IMAGE_CUTOFF and paper.get("url"):
            pending.append(paper)

    if not pending:
        return
    print(f"Enriching official previews for {len(pending)} recent papers…", flush=True)
    found = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(article_image, paper["url"]): paper for paper in pending}
        for completed, future in enumerate(as_completed(futures), 1):
            image_url = future.result()
            if image_url:
                futures[future]["image_url"] = image_url
                found += 1
            if completed % 100 == 0:
                print(f"  {completed}/{len(pending)} preview pages checked", flush=True)
    print(f"  {found} official previews found", flush=True)


def feed_image(item, summary_html: str, article_url: str) -> str:
    """Return an article image exposed by the publisher's own feed."""
    for node in item.iter():
        tag = node.tag.split("}")[-1].lower()
        if tag not in {"thumbnail", "content", "enclosure", "image"}:
            continue
        media_type = str(node.get("type", "")).lower()
        candidate = node.get("url") or node.get("href") or node.get("resource") or ""
        if candidate and (tag in {"thumbnail", "image"} or media_type.startswith("image/")):
            return normalize_image_url(urljoin(article_url, candidate))
    embedded = BeautifulSoup(summary_html, "html.parser").find("img")
    candidate = (embedded.get("src") or embedded.get("data-src") or "") if embedded else ""
    return normalize_image_url(urljoin(article_url, candidate)) if candidate else ""


def scrape_feed(journal: dict) -> list[dict]:
    """Use the journal's own RSS as a resilient direct-source fallback."""
    feed_url = journal.get("feed_url")
    if not feed_url:
        feed_url = journal["listing_url"].rsplit("/", 1)[0] + ".rss"
    # A failed fetch or invalid XML must not look like a healthy empty feed.
    root = ET.fromstring(fetch(feed_url))
    root_tag = root.tag.split("}")[-1].lower()
    if root_tag not in {"rss", "rdf", "feed"}:
        raise ValueError("Unexpected RSS/Atom document root")
    if root_tag in {"rss", "rdf"} and not any(
        child.tag.split("}")[-1] == "channel" for child in root
    ):
        raise ValueError("RSS document has no channel")
    papers: list[dict] = []
    items = [node for node in root.iter() if node.tag.split("}")[-1] in {"item", "entry"}]
    valid_items = 0
    for item in items:
        def field(name: str) -> str:
            node = next((child for child in item.iter() if child.tag.split("}")[-1] == name), None)
            if node is None:
                return ""
            return " ".join("".join(node.itertext()).split())

        title = field("title")
        link_node = next(
            (child for child in item
             if child.tag.split("}")[-1] == "link" and child.get("rel", "alternate") == "alternate"),
            None,
        )
        url = (link_node.get("href", "") if link_node is not None else "") or field("link")
        url = url or next((value for key, value in item.attrib.items() if key.split("}")[-1] == "about"), "")
        published = parse_date(field("date") or field("pubDate") or field("published") or field("updated"))
        if not title or not url:
            continue
        valid_items += 1
        if published and published < CUTOFF:
            continue
        url = urljoin(feed_url, url)
        summary_html = field("description") or field("summary") or field("content")
        image_url = feed_image(item, summary_html, url)
        summary = BeautifulSoup(summary_html, "html.parser").get_text(" ", strip=True)
        doi = field("doi") or field("identifier")
        doi = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", doi, flags=re.I).strip()
        if not doi:
            # Atom IDs and RSS GUIDs can be DOIs, but also carry unrelated identifiers.
            for identifier in (field("id"), field("guid")):
                candidate = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", identifier, flags=re.I)
                if re.fullmatch(r"10\.\d{4,9}/\S+", candidate):
                    doi = candidate
                    break
        if journal.get("enrich_articles", True) and (not summary or not doi):
            detail_summary, detail_doi, detail_image = article_details(url)
            summary = summary or detail_summary
            doi = doi or detail_doi
            image_url = image_url or detail_image
        papers.append({
            "id": doi or hashlib.sha1(url.encode()).hexdigest()[:16],
            "doi": doi,
            "title": title,
            "abstract": summary,
            "url": url,
            "published": published.date().isoformat() if published else "",
            "journal_id": journal["id"],
            "journal": journal["title"],
            "publisher": journal["publisher"],
            "source": feed_url,
            "image_url": image_url,
        })
    if items and not valid_items:
        raise ValueError("RSS/Atom entries have no usable titles and URLs")
    return papers


def scrape_listing(journal: dict, papers: list[dict]) -> None:
    """Append listing rows as pages succeed, preserving partial results on failure."""
    seen_urls: set[str] = set()
    reached_cutoff = False

    for page in range(1, int(journal.get("max_pages", 6)) + 1):
        query = urlencode({"searchType": "journalSearch", "sort": "PubDate", "page": page})
        url = f'{journal["listing_url"]}?{query}'
        soup = BeautifulSoup(fetch(url), "html.parser")
        links = soup.select('a[href*="/articles/"]')
        if page == 1 and not links:
            raise ValueError("No article links on first listing page (possibly an interstitial)")
        page_items = 0

        for link in links:
            if not link or not link.get("href"):
                continue
            card = link.find_parent(["article", "li"]) or link.parent
            article_url = urljoin("https://www.nature.com", link["href"].split("?")[0])
            if article_url in seen_urls:
                continue
            seen_urls.add(article_url)
            title = text_of(link)
            if not title:
                continue
            time_node = card.find("time")
            published = parse_date((time_node.get("datetime") if time_node else "") or text_of(time_node))
            if published and published < CUTOFF:
                reached_cutoff = True
                continue
            summary_node = card.select_one(".c-card__summary") or card.select_one("[data-test='article-description']")
            summary = text_of(summary_node)
            image_node = card.find("img")
            image_url = ""
            if image_node:
                image_url = image_node.get("src") or image_node.get("data-src") or ""
                if not image_url and image_node.get("srcset"):
                    image_url = image_node["srcset"].split(",")[-1].strip().split(" ")[0]
                image_url = normalize_image_url(urljoin(article_url, image_url))
            doi_match = re.search(r"/articles/(10\.\d{4,9}/[^/?#]+)", article_url)
            doi = doi_match.group(1) if doi_match else ""
            if not summary or not doi:
                detail_summary, detail_doi, detail_image = article_details(article_url)
                summary = summary or detail_summary
                doi = doi or detail_doi
                image_url = image_url or detail_image
            paper_id = doi or hashlib.sha1(article_url.encode()).hexdigest()[:16]
            papers.append({
                "id": paper_id,
                "doi": doi,
                "title": title,
                "abstract": summary,
                "url": article_url,
                "published": published.date().isoformat() if published else "",
                "journal_id": journal["id"],
                "journal": journal["title"],
                "publisher": journal["publisher"],
                "source": url,
                "image_url": image_url,
            })
            page_items += 1

        if page_items == 0 or reached_cutoff:
            break
        time.sleep(0.35)


@dataclass
class JournalRefresh:
    papers: list[dict] = field(default_factory=list)
    successful_sources: list[str] = field(default_factory=list)
    source_errors: dict[str, str] = field(default_factory=dict)


def paper_key(paper: dict) -> str:
    return paper.get("doi") or paper.get("url") or paper.get("id")


def merge_paper(preferred: dict, other: dict) -> dict:
    """Keep the preferred record, including its freshness; fill metadata gaps."""
    merged = dict(preferred)
    for key in ("doi", "title", "abstract", "url", "published", "image_url"):
        if not merged.get(key) and other.get(key):
            merged[key] = other[key]
    return merged


def scrape_journal(journal: dict) -> JournalRefresh:
    result = JournalRefresh()
    # Even after an HTTP error or partial listing, try the journal's own RSS.
    if journal.get("listing_url"):
        try:
            scrape_listing(journal, result.papers)
            result.successful_sources.append("html")
        except Exception as error:
            result.source_errors["html"] = f"{type(error).__name__}: {error}"
    try:
        result.papers.extend(scrape_feed(journal))
        result.successful_sources.append("rss")
    except Exception as error:
        result.source_errors["rss"] = f"{type(error).__name__}: {error}"

    unique: dict[str, dict] = {}
    for paper in result.papers:
        key = paper_key(paper)
        unique[key] = merge_paper(unique[key], paper) if key in unique else paper
    result.papers = list(unique.values())
    return result


def within_index_window(paper: dict) -> bool:
    published = parse_date(paper.get("published"))
    return published is None or published >= CUTOFF


def refresh_journal(journal: dict, previous: dict, prior_rows: list[dict], now: str) -> tuple[list[dict], dict]:
    result = scrape_journal(journal)
    journal_id = journal["id"]
    old_status = previous.get("journal_status", {}).get(journal_id, {})
    # Legacy snapshots did not track refresh timestamps per journal. A dated
    # successful journal may use that snapshot timestamp, never a failed one.
    legacy_success = (
        previous.get("generated_at")
        if journal_id in previous.get("latest_by_journal", {})
        and journal_id not in previous.get("errors", {}) else None
    )
    last_success = old_status.get("last_success_at") or legacy_success
    last_complete = old_status.get("last_complete_at") or legacy_success
    old_by_key = {paper_key(paper): paper for paper in prior_rows}
    fresh: dict[str, dict] = {}
    for paper in result.papers:
        key = paper_key(paper)
        item = merge_paper(paper, old_by_key.get(key, {}))
        item.pop("stale", None)
        fresh[key] = item

    rows = dict(fresh)
    retained = 0
    if result.source_errors:
        # A feed can be shorter than the HTML listing. Do not erase its
        # older coverage on partial refresh or when both sources fail.
        for key, paper in old_by_key.items():
            if key not in rows and within_index_window(paper):
                rows[key] = {**paper, "stale": True}
                retained += 1

    if result.successful_sources:
        last_success = now
    if not result.source_errors:
        status = "ok"
        last_complete = now
    elif result.successful_sources or fresh:
        status = "degraded"
    else:
        status = "stale" if retained else "failed"

    return list(rows.values()), {
        "status": status,
        "checked_at": now,
        "last_success_at": last_success,
        "last_complete_at": last_complete,
        "successful_sources": result.successful_sources,
        "source_errors": result.source_errors,
        "fresh_count": len(fresh),
        "retained_count": retained,
    }


def main() -> None:
    journals = json.loads(JOURNALS_PATH.read_text(encoding="utf-8"))
    previous: dict = {}
    if OUTPUT_PATH.exists():
        try:
            previous = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            previous = {}
    previous_by_journal: dict[str, list[dict]] = {}
    existing_images: dict[str, str] = {}
    for paper in previous.get("papers", []):
        previous_by_journal.setdefault(paper.get("journal_id"), []).append(paper)
        if paper.get("image_url"):
            existing_images[paper_key(paper)] = paper["image_url"]

    all_papers: list[dict] = []
    latest: dict[str, str] = {}
    errors: dict[str, str] = {}
    journal_status: dict[str, dict] = {}

    for journal in journals:
        journal_id = journal["id"]
        print(f'Checking {journal["title"]}…', flush=True)
        rows, status = refresh_journal(
            journal, previous, previous_by_journal.get(journal_id, []),
            datetime.now(timezone.utc).isoformat(),
        )
        journal_status[journal_id] = status
        all_papers.extend(rows)
        dates = [paper["published"] for paper in rows if paper.get("published")]
        if dates:
            latest[journal_id] = max(dates)
        if status["source_errors"]:
            errors[journal_id] = "; ".join(f"{source}: {error}" for source, error in status["source_errors"].items())
        print(f'  {status["status"]}: {status["fresh_count"]} fresh, {status["retained_count"]} retained', flush=True)
        for source, error in status["source_errors"].items():
            print(f"  {source} failed: {error}", flush=True)

    if BACKFILL_PATH.exists():
        backfill = json.loads(BACKFILL_PATH.read_text(encoding="utf-8"))
        for paper in backfill:
            if not paper.get("abstract"):
                abstract, doi, image_url = article_details(paper["url"])
                paper["abstract"] = abstract
                paper["doi"] = paper.get("doi") or doi
                paper["image_url"] = paper.get("image_url") or image_url
            all_papers.append(paper)

    # Scraped or retained records precede backfill, which may fill missing
    # metadata but must not overwrite the status of an existing record.
    deduplicated: dict[str, dict] = {}
    for paper in all_papers:
        key = paper_key(paper)
        deduplicated[key] = merge_paper(deduplicated[key], paper) if key in deduplicated else paper
    papers = sorted(deduplicated.values(), key=lambda paper: paper["published"], reverse=True)
    enrich_recent_images(papers, existing_images)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Direct publisher journal and article pages",
        "latest_by_journal": latest,
        "errors": errors,
        "journal_status": journal_status,
        "papers": papers,
    }
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {len(papers)} unique papers", flush=True)


if __name__ == "__main__":
    main()
