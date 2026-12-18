#!/usr/bin/env python3
"""Collect recent papers from publisher journal pages without scholarly aggregators."""

from __future__ import annotations

import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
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
        if not paper["image_url"] and published and published >= IMAGE_CUTOFF and paper.get("url"):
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
    try:
        root = ET.fromstring(fetch(feed_url))
    except Exception:
        return []
    papers: list[dict] = []
    items = [node for node in root.iter() if node.tag.split("}")[-1] in {"item", "entry"}]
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
        if not title or not url or (published and published < CUTOFF):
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
    return papers


def scrape_journal(journal: dict) -> list[dict]:
    # Publishers that expose an official RSS/Atom feed do not need a
    # site-specific HTML scraper. The same normalized paper schema is used.
    if journal.get("feed_url") and not journal.get("listing_url"):
        return scrape_feed(journal)

    papers: list[dict] = []
    seen_urls: set[str] = set()
    reached_cutoff = False

    for page in range(1, int(journal.get("max_pages", 6)) + 1):
        query = urlencode({"searchType": "journalSearch", "sort": "PubDate", "page": page})
        url = f'{journal["listing_url"]}?{query}'
        soup = BeautifulSoup(fetch(url), "html.parser")
        links = soup.select('a[href*="/articles/"]')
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

    # Nature's listing HTML can occasionally be replaced by a cookie/bot page.
    # Its own RSS feed is merged every time, so direct publisher coverage remains
    # available even when that happens.
    papers.extend(scrape_feed(journal))
    return list({paper["doi"] or paper["url"]: paper for paper in papers}.values())


def main() -> None:
    journals = json.loads(JOURNALS_PATH.read_text(encoding="utf-8"))
    existing_images: dict[str, str] = {}
    if OUTPUT_PATH.exists():
        try:
            previous = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
            existing_images = {
                paper.get("doi") or paper.get("url") or paper.get("id"): paper.get("image_url", "")
                for paper in previous.get("papers", [])
                if paper.get("image_url")
            }
        except (OSError, ValueError, TypeError):
            existing_images = {}
    all_papers: list[dict] = []
    latest: dict[str, str] = {}
    errors: dict[str, str] = {}

    for journal in journals:
        print(f'Checking {journal["title"]}…', flush=True)
        try:
            papers = scrape_journal(journal)
            all_papers.extend(papers)
            dates = [paper["published"] for paper in papers if paper["published"]]
            if dates:
                latest[journal["id"]] = max(dates)
            print(f'  {len(papers)} papers collected', flush=True)
        except Exception as error:
            errors[journal["id"]] = f"{type(error).__name__}: {error}"
            print(f"  failed: {errors[journal['id']]}", flush=True)

    if BACKFILL_PATH.exists():
        backfill = json.loads(BACKFILL_PATH.read_text(encoding="utf-8"))
        for paper in backfill:
            if not paper.get("abstract"):
                abstract, doi, image_url = article_details(paper["url"])
                paper["abstract"] = abstract
                paper["doi"] = paper.get("doi") or doi
                paper["image_url"] = paper.get("image_url") or image_url
            all_papers.append(paper)

    deduplicated = {paper["doi"] or paper["url"]: paper for paper in all_papers}
    papers = sorted(deduplicated.values(), key=lambda paper: paper["published"], reverse=True)
    enrich_recent_images(papers, existing_images)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "Direct publisher journal and article pages",
        "latest_by_journal": latest,
        "errors": errors,
        "papers": papers,
    }
    OUTPUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {len(papers)} unique papers", flush=True)


if __name__ == "__main__":
    main()
