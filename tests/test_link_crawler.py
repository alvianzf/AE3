import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ingestion import link_crawler


class _FakeResponse:
    def __init__(self, data: bytes, headers: dict[str, str] | None = None):
        self._buf = io.BytesIO(data)
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class LinkCrawlerTests(unittest.TestCase):
    def test_extract_reference_urls_filters_and_deduplicates(self):
        text = (
            "See https://pubmed.ncbi.nlm.nih.gov/12345678/, and also "
            "https://example.org/paper.pdf). Ignore https://localhost:8000/test, "
            "http://thehormone, http://192.168.1.5/admin, https://facebook.com/page, "
            "https://example.org/chart.png, and duplicate "
            "https://pubmed.ncbi.nlm.nih.gov/12345678/."
        )
        urls = link_crawler.extract_reference_urls(
            text, exclude_url="https://example.org/paper.pdf"
        )
        self.assertEqual(urls, ["https://pubmed.ncbi.nlm.nih.gov/12345678/"])

    def test_fetch_url_to_temp_file_streams_pdf(self):
        pdf_bytes = b"%PDF-1.4\n%test pdf payload\n"
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "urllib.request.urlopen",
                return_value=_FakeResponse(pdf_bytes, {"Content-Type": "application/pdf"}),
            ):
                kind, path, filename, media_type = link_crawler.fetch_url_to_temp_file(
                    "https://example.org/docs/thyroid-guide.pdf", Path(tmp)
                )
                self.assertEqual(kind, "pdf")
                self.assertTrue(filename.endswith(".pdf"))
                self.assertEqual(media_type, "application/pdf")
                self.assertEqual(path.read_bytes(), pdf_bytes)

    def test_fetch_url_to_temp_file_strips_html_to_txt(self):
        html_bytes = b"<html><body><script>bad()</script><h1>Study</h1><p>Vitamin D optimal range.</p></body></html>"
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "urllib.request.urlopen",
                return_value=_FakeResponse(html_bytes, {"Content-Type": "text/html; charset=utf-8"}),
            ):
                kind, path, filename, media_type = link_crawler.fetch_url_to_temp_file(
                    "https://example.org/articles/vitamin-d", Path(tmp)
                )
                self.assertEqual(kind, "txt")
                self.assertTrue(filename.endswith(".txt"))
                self.assertEqual(media_type, "text/plain")
                content = path.read_text(encoding="utf-8")
                self.assertIn("Study", content)
                self.assertIn("Vitamin D optimal range.", content)
                self.assertNotIn("bad()", content)

    def test_fetch_url_rejects_oversized_content_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "urllib.request.urlopen",
                return_value=_FakeResponse(
                    b"x",
                    {"Content-Type": "text/html", "Content-Length": str(50 * 1024 * 1024)},
                ),
            ):
                with self.assertRaises(ValueError):
                    link_crawler.fetch_url_to_temp_file("https://example.org/huge", Path(tmp))

    def test_enqueue_links_deduplicates_seen_urls(self):
        link_crawler._seen_urls.clear()
        link_crawler._seen_set.clear()
        link_crawler._queue = None
        first = link_crawler.enqueue_links(
            ["https://example.org/a", "https://example.org/a/", "https://example.org/b"],
            parent_document_id="parent-123",
        )
        second = link_crawler.enqueue_links(["https://example.org/a"])
        self.assertEqual(first, 2)
        self.assertEqual(second, 0)

    def test_expand_citation_weights_inherits_parent_weight(self):
        from unittest.mock import MagicMock
        from app.graph import store

        mock_sess = MagicMock()
        mock_sess.run.return_value.data.return_value = [
            {"parent_id": "doc-expert-1", "child_id": "doc-ref-a"},
            {"parent_id": "doc-expert-1", "child_id": "doc-ref-override"},
        ]
        ctx = MagicMock()
        ctx.__enter__.return_value = mock_sess
        ctx.__exit__.return_value = False
        with patch("app.graph.store.session", return_value=ctx):
            expanded = store.expand_citation_weights({"doc-expert-1": 9, "doc-ref-override": 3})
        self.assertEqual(expanded["doc-ref-a"], 9)
        self.assertEqual(expanded["doc-ref-override"], 3)


if __name__ == "__main__":
    unittest.main()
