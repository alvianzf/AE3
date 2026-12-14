"""Background reference-link crawler for ingested Knowledge Base documents.

When a KB document contains reference URLs (e.g. citations, guidelines,
lecture slide links), this module extracts those URLs and queues them to a
dedicated, single-concurrency background worker so the main ingestion pipeline
is never blocked.

Memory safety (OOM prevention):
- Bounded in-process queue (`maxsize=256`) with non-blocking `enqueue_links()`.
- Single worker (`concurrency=1`): at most one URL is fetched/parsed at a time.
- Streaming download in 64 KB chunks directly to a temporary file on disk with
  strict size caps (25 MB for PDFs, 5 MB for HTML/text).
- Depth-1 only: crawled reference documents are ingested with `crawl_refs=False`
  so they never recursively enqueue more links.
- Hands off the extracted `.pdf` or `.txt` to the existing `ingestion_queue`
  (which itself caps concurrent `_run_ingest` jobs to `cfg.ingestion_concurrency`).
"""
from __future__ import annotations

import asyncio
import gc
import ipaddress
import json
import logging
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Callable

from fastapi import HTTPException

from .. import scraper

_log = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)
_TRAILING_PUNCT = ".,;:!?)]}>\"'"

_MAX_LINKS_PER_DOC = 15
_MAX_QUEUE_SIZE = 256
_MAX_SEEN_URLS = 5_000
_CHUNK_BYTES = 64 * 1024
_MAX_HTML_BYTES = 5 * 1024 * 1024
_MAX_PDF_BYTES = 25 * 1024 * 1024

_SKIP_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
    ".mp4", ".mp3", ".wav", ".avi", ".mov", ".zip", ".tar", ".gz",
}

_SKIP_DOMAINS = {
    "facebook.com", "www.facebook.com",
    "instagram.com", "www.instagram.com",
    "twitter.com", "www.twitter.com", "x.com", "www.x.com",
    "tiktok.com", "www.tiktok.com",
    "youtube.com", "www.youtube.com", "youtu.be",
    "linkedin.com", "www.linkedin.com",
}

_queue: asyncio.Queue | None = None
_loop: asyncio.AbstractEventLoop | None = None
_workers: list[asyncio.Task] = []
_seen_urls: deque[str] = deque()
_seen_set: set[str] = set()
_process_fn: Callable | None = None


def _is_safe_public_url(url: str) -> bool:
    """Reject non-http(s), localhost, and private/link-local IP literals (SSRF guard)."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    host = (parsed.hostname or "").lower()
    if not host or "." not in host or host in ("localhost", "localhost.localdomain"):
        return False
    if host in _SKIP_DOMAINS:
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        pass
    path_lower = parsed.path.lower()
    if any(path_lower.endswith(ext) for ext in _SKIP_EXTENSIONS):
        return False
    return True


def extract_reference_urls(
    text: str,
    *,
    exclude_url: str | None = None,
    limit: int = _MAX_LINKS_PER_DOC,
) -> list[str]:
    """Extract unique, crawlable http(s) reference URLs from document text."""
    if not text:
        return []
    exclude_norm = exclude_url.strip().rstrip("/") if exclude_url else ""
    found: list[str] = []
    seen: set[str] = set()
    for match in _URL_RE.findall(text):
        url = match.rstrip(_TRAILING_PUNCT)
        if not url or not _is_safe_public_url(url):
            continue
        norm = url.rstrip("/")
        if exclude_norm and norm == exclude_norm:
            continue
        if norm in seen:
            continue
        seen.add(norm)
        found.append(url)
        if len(found) >= limit:
            break
    return found


def _slug_filename(url: str, ext: str) -> str:
    parsed = urllib.parse.urlparse(url)
    raw = f"{parsed.netloc}{parsed.path}".strip("/")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")
    if not slug:
        slug = "reference"
    if len(slug) > 90:
        slug = slug[:90].rstrip("_")
    if slug.lower().endswith(ext):
        return slug
    return f"{slug}{ext}"


def _fetch_via_go_service(url: str, tmp_dir: Path, service_url: str) -> tuple[str, Path, str, str] | None:
    """Delegate HTTP streaming & HTML stripping to the Go `clinic-crawler`
    service on localhost. Returns None when a headless browser fallback is
    needed or the Go service is unavailable."""
    endpoint = f"{service_url.rstrip('/')}/fetch"
    payload = json.dumps({"url": url, "tmp_dir": str(tmp_dir)}).encode("utf-8")
    req = urllib.request.Request(
        endpoint, data=payload, method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 413):
            raise ValueError(f"Crawler rejected {url}: HTTP {exc.code}") from exc
        _log.debug("Go crawler service error (%s) for %s; falling back to Python", exc.code, url)
        return None
    except Exception as exc:
        _log.debug("Go crawler service unreachable (%s); falling back to Python", exc)
        return None

    if data.get("needs_browser"):
        stripped = scraper._strip_text(scraper._fetch_via_browser(url))
        if not stripped.strip():
            raise ValueError(f"Empty page after browser fetch: {url}")
        filename = _slug_filename(url, ".txt")
        txt_path = tmp_dir / filename
        txt_path.write_text(stripped, encoding="utf-8")
        return "txt", txt_path, filename, "text/plain"

    if data.get("path") and data.get("kind") in ("pdf", "txt"):
        return data["kind"], Path(data["path"]), data["filename"], data["media_type"]
    return None


def fetch_url_to_temp_file(url: str, tmp_dir: Path) -> tuple[str, Path, str, str]:
    """Stream `url` to a temporary `.pdf` or `.txt` file under `tmp_dir`.

    Uses the Go `clinic-crawler` microservice when `LINK_CRAWLER_URL` is
    configured, falling back to in-process Python/Playwright when needed.
    """
    if not _is_safe_public_url(url):
        raise ValueError(f"URL not allowed for crawling: {url}")

    go_url = os.environ.get("LINK_CRAWLER_URL", "").strip()
    if go_url:
        res = _fetch_via_go_service(url, tmp_dir, go_url)
        if res is not None:
            return res

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ClinicLibraryBot/1.0)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            content_type = (resp.headers.get("Content-Type") or "").lower()
            content_len = resp.headers.get("Content-Length")
            is_pdf_hint = "application/pdf" in content_type or urllib.parse.urlparse(url).path.lower().endswith(".pdf")
            max_bytes = _MAX_PDF_BYTES if is_pdf_hint else _MAX_HTML_BYTES
            if content_len and content_len.isdigit() and int(content_len) > max_bytes:
                raise ValueError(f"Referenced file exceeds size cap ({content_len} bytes): {url}")

            raw_path = tmp_dir / "download.bin"
            total = 0
            first_bytes = b""
            with raw_path.open("wb") as f:
                while True:
                    chunk = resp.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    if not first_bytes:
                        first_bytes = chunk[:8]
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Referenced response exceeded size cap ({max_bytes} bytes): {url}")
                    f.write(chunk)

        is_pdf = first_bytes.startswith(b"%PDF") or is_pdf_hint
        if is_pdf and first_bytes.startswith(b"%PDF"):
            filename = _slug_filename(url, ".pdf")
            pdf_path = tmp_dir / filename
            raw_path.rename(pdf_path)
            return "pdf", pdf_path, filename, "application/pdf"

        html_text = raw_path.read_text(encoding="utf-8", errors="replace")
        raw_path.unlink(missing_ok=True)
        stripped = scraper._strip_text(html_text)
        if not stripped.strip():
            # JS-rendered SPA fallback
            stripped = scraper._strip_text(scraper._fetch_via_browser(url))
        filename = _slug_filename(url, ".txt")
        txt_path = tmp_dir / filename
        txt_path.write_text(stripped, encoding="utf-8")
        return "txt", txt_path, filename, "text/plain"

    except urllib.error.HTTPError as exc:
        if exc.code not in scraper._BOT_BLOCK_CODES:
            raise ValueError(f"HTTP {exc.code} fetching {url}") from exc
        stripped = scraper._strip_text(scraper._fetch_via_browser(url))
        if not stripped.strip():
            raise ValueError(f"Empty page after browser fetch: {url}")
        filename = _slug_filename(url, ".txt")
        txt_path = tmp_dir / filename
        txt_path.write_text(stripped, encoding="utf-8")
        return "txt", txt_path, filename, "text/plain"


def _remember_url(norm_url: str) -> bool:
    """Return True if `norm_url` was not seen yet (and record it)."""
    if norm_url in _seen_set:
        return False
    if len(_seen_urls) >= _MAX_SEEN_URLS:
        oldest = _seen_urls.popleft()
        _seen_set.discard(oldest)
    _seen_urls.append(norm_url)
    _seen_set.add(norm_url)
    return True


def _get_queue() -> asyncio.Queue:
    global _queue
    if _queue is None:
        _queue = asyncio.Queue(maxsize=_MAX_QUEUE_SIZE)
    return _queue


def register_processor(fn: Callable) -> None:
    """Register the synchronous function `(url, owner, personal, uploaded_by, doc_kind) -> None`
    that fetches, stages, and queues a crawled link for ingestion."""
    global _process_fn
    _process_fn = fn


async def _worker() -> None:
    queue = _get_queue()
    while True:
        url, owner, personal, uploaded_by, doc_kind, parent_document_id = await queue.get()
        try:
            if _process_fn is not None:
                await asyncio.to_thread(
                    _process_fn, url, owner, personal, uploaded_by, doc_kind, parent_document_id
                )
        except Exception:
            _log.warning("link crawler failed for %s", url, exc_info=True)
        finally:
            gc.collect()
            queue.task_done()


def start_workers() -> None:
    """Start the single background link-crawler worker. Idempotent."""
    global _loop
    if _workers:
        return
    _loop = asyncio.get_running_loop()
    _workers.append(asyncio.create_task(_worker()))


def _put_nowait_safe(q: asyncio.Queue, item: tuple) -> None:
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        _log.warning("link crawler queue full (%d); skipping %s", _MAX_QUEUE_SIZE, item[0])


def enqueue_links(
    urls: list[str],
    *,
    owner: str | None = None,
    personal: bool = False,
    uploaded_by: str = "",
    doc_kind: str = "article",
    parent_document_id: str | None = None,
) -> int:
    """Thread-safe non-blocking enqueue of extracted URLs."""
    if not urls:
        return 0
    q = _get_queue()
    queued = 0
    for url in urls:
        norm = url.rstrip("/")
        if not _remember_url(norm):
            continue
        item = (url, owner, personal, uploaded_by, doc_kind, parent_document_id)
        if _loop is not None and _loop.is_running():
            _loop.call_soon_threadsafe(_put_nowait_safe, q, item)
            queued += 1
        else:
            try:
                q.put_nowait(item)
                queued += 1
            except asyncio.QueueFull:
                _log.warning("link crawler queue full (%d); skipping %s", _MAX_QUEUE_SIZE, url)
                break
    return queued
