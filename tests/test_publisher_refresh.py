"""Offline regressions for the daily index; never contact publishers or send mail."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import scrape_publishers as scraper
from scripts import send_alerts


NOW = "2026-12-29T12:00:00+00:00"
OLD = "2026-12-28T12:00:00+00:00"
JOURNAL = {"id": "nature-test", "title": "Nature Test", "publisher": "Example",
           "listing_url": "https://example.org/journal/articles", "max_pages": 2,
           "feed_url": "https://example.org/journal.rss", "enrich_articles": False}
RSS_ONLY = {k: v for k, v in JOURNAL.items() if k != "listing_url"}
RECENT = "2026-12-27"
PREVIOUS = {"generated_at": OLD, "latest_by_journal": {"nature-test": RECENT}, "errors": {}}


def paper(doi, date=RECENT):
    return {"id": doi, "doi": doi, "title": "Microfluidic research",
            "abstract": "Experiment", "url": f"https://example.org/{doi}",
            "published": date, "journal_id": JOURNAL["id"], "journal": JOURNAL["title"],
            "publisher": JOURNAL["publisher"], "source": "fixture", "image_url": ""}


def rss(*dois, date=RECENT):
    items = "".join(f"<item><title>Paper {doi}</title><link>https://example.org/{doi}</link>"
                    f"<doi>{doi}</doi><date>{date}</date><description>Summary</description></item>"
                    for doi in dois)
    return f"<rss><channel><title>Journal</title>{items}</channel></rss>"


def fail(url):
    raise HTTPError(url, 503, "Service Unavailable", None, None)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.cutoff = patch.object(scraper, "CUTOFF", scraper.parse_date("2026-06-22"))
        self.cutoff.start()
        self.addCleanup(self.cutoff.stop)

    def test_html_503_still_attempts_rss_and_retains_previous(self):
        def fetch(url):
            if url == JOURNAL["feed_url"]:
                return rss("10.1234/new")
            fail(url)
        with patch.object(scraper, "fetch", side_effect=fetch) as calls:
            rows, status = scraper.refresh_journal(JOURNAL, PREVIOUS, [paper("10.1234/old")], NOW)
        self.assertEqual(calls.call_count, 2)
        self.assertEqual(status["status"], "degraded")
        self.assertEqual(status["successful_sources"], ["rss"])
        self.assertEqual(status["last_complete_at"], OLD)
        self.assertEqual(status["last_success_at"], NOW)
        self.assertEqual(status["retained_count"], 1)
        self.assertFalse(rows[0].get("stale", False))
        self.assertTrue(rows[1]["stale"])

    def test_both_fail_preserves_recent_rows_and_last_success(self):
        prior = [paper("10.1234/recent"), paper("10.1234/expired", "2025-01-01")]
        with patch.object(scraper, "fetch", side_effect=fail):
            rows, status = scraper.refresh_journal(JOURNAL, PREVIOUS, prior, NOW)
        self.assertEqual(status["status"], "stale")
        self.assertEqual(set(status["source_errors"]), {"html", "rss"})
        self.assertEqual(status["last_success_at"], OLD)
        self.assertEqual(status["last_complete_at"], OLD)
        self.assertEqual([p["doi"] for p in rows], ["10.1234/recent"])
        self.assertTrue(rows[0]["stale"])

    def test_both_fail_without_prior_is_failed_not_zero(self):
        with patch.object(scraper, "fetch", side_effect=fail):
            rows, status = scraper.refresh_journal(JOURNAL, {}, [], NOW)
        self.assertEqual(rows, [])
        self.assertEqual(status["status"], "failed")
        self.assertIsNone(status["last_success_at"])

    def test_healthy_feed_zero_is_not_stale(self):
        with patch.object(scraper, "fetch", return_value=rss()):
            rows, status = scraper.refresh_journal(RSS_ONLY, PREVIOUS, [], NOW)
        self.assertEqual(rows, [])
        self.assertEqual(status["status"], "ok")
        self.assertEqual(status["last_complete_at"], NOW)
        self.assertEqual(status["source_errors"], {})

    def test_healthy_feed_all_old_is_valid_empty(self):
        with patch.object(scraper, "fetch", return_value=rss("10.1234/expired", date="2025-01-01")):
            rows, status = scraper.refresh_journal(RSS_ONLY, PREVIOUS, [], NOW)
        self.assertFalse(rows)
        self.assertEqual(status["status"], "ok")

    def test_malformed_or_interstitial_feed_is_not_healthy(self):
        for invalid in ("not XML", "<html><body>Blocked</body></html>", "<rss/>",
                        "<rss><channel><item><title>No link</title></item></channel></rss>"):
            with self.subTest(invalid=invalid):
                with patch.object(scraper, "fetch", return_value=invalid):
                    _, status = scraper.refresh_journal(RSS_ONLY, {}, [], NOW)
                self.assertEqual(status["status"], "failed")

    def test_partial_html_keeps_rows_and_rss(self):
        listing = '<article><a href="/articles/10.1234/listed">Listed</a>' \
                  '<time datetime="2026-12-27"/><div class="c-card__summary">Text</div></article>'
        def fetch(url):
            if url == JOURNAL["feed_url"]:
                return rss("10.1234/feed")
            if "page=1" in url:
                return listing
            fail(url)
        with patch.object(scraper, "fetch", side_effect=fetch), patch.object(scraper.time, "sleep"):
            rows, status = scraper.refresh_journal(JOURNAL, {}, [], NOW)
        self.assertEqual({p["doi"] for p in rows}, {"10.1234/listed", "10.1234/feed"})
        self.assertEqual(status["status"], "degraded")

    def test_recovery_removes_stale_marker(self):
        cached = {**paper("10.1234/recovered"), "stale": True}
        with patch.object(scraper, "fetch", return_value=rss("10.1234/recovered")):
            rows, status = scraper.refresh_journal(RSS_ONLY, {}, [cached], NOW)
        self.assertEqual(len(rows), 1)
        self.assertNotIn("stale", rows[0])
        self.assertEqual(status["status"], "ok")

    def test_main_preserves_cached_record_despite_backfill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, index, backfill = [root / name for name in ("journals.json", "papers.json", "backfill.json")]
            config.write_text(json.dumps([JOURNAL]))
            saved = paper("10.1234/previous")
            index.write_text(json.dumps({**PREVIOUS, "papers": [saved]}))
            backfill.write_text(json.dumps([{**saved, "abstract": "Backfill"}]))
            with patch.multiple(scraper, JOURNALS_PATH=config, OUTPUT_PATH=index, BACKFILL_PATH=backfill), \
                 patch.object(scraper, "fetch", side_effect=fail), patch.object(scraper, "enrich_recent_images"):
                scraper.main()
            snapshot = json.loads(index.read_text())
        self.assertIn(JOURNAL["id"], snapshot["errors"])
        self.assertEqual(snapshot["journal_status"][JOURNAL["id"]]["status"], "stale")
        self.assertEqual(len(snapshot["papers"]), 1)
        self.assertTrue(snapshot["papers"][0]["stale"])
        self.assertEqual(snapshot["latest_by_journal"][JOURNAL["id"]], RECENT)

    def test_stale_articles_do_not_retry_image_fetch(self):
        cached = {**paper("10.1234/cached"), "stale": True}
        with patch.object(scraper, "article_image") as fetch_image, \
             patch.object(scraper, "IMAGE_CUTOFF", scraper.parse_date("2026-09-01")):
            scraper.enrich_recent_images([cached], {})
        fetch_image.assert_not_called()

    def test_cached_rows_not_emailed_as_new(self):
        fresh = paper("10.1234/fresh")
        stale = {**paper("10.1234/cached"), "stale": True}
        profile = {"user_id": "fake", "interests": "microfluidic research", "unsubscribe_token": "fake"}
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "papers.json"
            index.write_text(json.dumps({"papers": [stale, fresh]}))
            with patch.multiple(send_alerts, PAPERS_PATH=index, SUPABASE_URL="fake", SERVICE_KEY="fake",
                                RESEND_KEY="fake", DRY_RUN=True), \
                 patch.object(send_alerts, "supabase", side_effect=[[profile], []]), \
                 patch.object(send_alerts, "get_user_email", return_value="fixture@example.invalid"), \
                 patch.object(send_alerts, "score", return_value=(90, ["fixture"])), \
                 patch.object(send_alerts, "send_email") as send:
                self.assertEqual(send_alerts.main(), 0)
        send.assert_called_once()
        self.assertEqual([entry[0]["doi"] for entry in send.call_args.args[1]], [fresh["doi"]])


if __name__ == "__main__":
    unittest.main()
