"""Re-chunk + re-embed every existing library document in place, to
pick up this session's chunking/embedding fixes (boilerplate-stripped
chunking + contextual chunk embeddings) without changing a document's
id, title, grade, folder, privacy, or topics.

Deliberately NOT the existing "replace a document" path
(app/main.py's _ingest_pages with `replaces=`) — that calls
store.ingest_document(), which always mints a brand-new document_id,
orphaning every past consult/library-chat citation of the old one (and
has its own pre-existing bug: it never cleans up the old id's pgvector
rows). This script uses the new store.rechunk_document() instead —
same document_id throughout, only the Chunk subgraph (and its pgvector
mirror) actually gets replaced. See that function's docstring for the
full reasoning.

Not a production code path — a standalone, one-off maintenance script,
same spirit as scripts/shadow_eval_agentic.py. Needs the archived
original file for each document (app/originals.py); a document with no
archived original is skipped and reported, never guessed at from its
(lossy) stored body text.

Also re-runs knowledge-graph entity/relationship extraction per passage
(app.ingestion.pipeline.extract_graph), same as a real ingest —
skipping it would leave deep_research's graph traversal with zero
entities to traverse from for every document this touches. That's the
expensive part (one LLM call per passage, same as original ingestion)
and the reason this is meant to run as a long background job, not an
inline fix.

Usage:
    PYTHONPATH=. python scripts/reingest_library.py \\
        [--min-grade 1] [--limit N] [--document-id ID ...]

Prints one line per document (OK/SKIP/FAIL) as it goes, then a summary.
Safe to re-run or interrupt: rechunk_document() replaces a document's
chunks idempotently, so a partial run just redoes already-done
documents harmlessly if restarted from the top.
"""
from __future__ import annotations

import argparse
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from app import originals
from app.clients.llm_client import Role, get_client
from app.graph import store
from app.ingestion.pipeline import (
    chunk_embedding_text, extract_graph, generate_chunk_context, strip_repeated_boilerplate,
)
from app.main import _extract_pages
from app.retrieval import pgvector_store

logging.basicConfig(level=logging.WARNING, format="%(message)s")


def _rechunk_one(doc: dict) -> str:
    document_id, filename, title = doc["id"], doc["filename"], doc["title"]
    original_path = originals.path(document_id, filename)
    if original_path is None:
        return f"SKIP  {title!r} — no archived original on disk"

    raw = original_path.read_bytes()
    try:
        pages = _extract_pages(filename, raw)
    except ValueError as exc:
        return f"FAIL  {title!r} — page extraction: {exc}"

    pages = strip_repeated_boilerplate(pages)
    passages = store.chunk_pages(pages)
    if not passages:
        return f"SKIP  {title!r} — no extractable text"

    # Real LLM-written per-chunk context (generate_chunk_context()) — the
    # full version chunk_embedding_text() used to defer for cost, same
    # reasoning and same concurrency pattern as the extract_graph()
    # fan-out just below. Uses the document's real title (known here,
    # unlike pipeline.py's ingest() which hasn't finished reading it yet
    # at this point in the parallel flow).
    contexts: list[str] = [""] * len(passages)

    def _context(i: int, chunk_text: str) -> tuple[int, str]:
        blurb, _usage = generate_chunk_context(title, chunk_text)
        return i, blurb

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_context, i, p["text"]) for i, p in enumerate(passages)]
        for future in as_completed(futures):
            i, blurb = future.result()
            contexts[i] = blurb

    embeddings = get_client(Role.EMBEDDER).embed(
        [chunk_embedding_text(filename, p["text"], contexts[i]) for i, p in enumerate(passages)])
    for p, e in zip(passages, embeddings):
        p["embedding"] = e

    entities_per_passage: list[list[dict]] = [[] for _ in passages]
    relationships: list[dict] = []

    def _extract(i: int, text: str) -> tuple[int, list[dict], list[dict]]:
        try:
            graph = extract_graph(text)
            return i, graph["entities"], graph["relationships"]
        except Exception as exc:
            logging.warning("graph extraction failed for a passage of %s: %s", filename, exc)
            return i, [], []

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_extract, i, p["text"]) for i, p in enumerate(passages)]
        for future in as_completed(futures):
            i, entities, rels = future.result()
            entities_per_passage[i] = entities
            relationships.extend(rels)

    store.rechunk_document(document_id, passages, entities_per_passage, relationships)

    pgvector_store.delete_document(document_id)
    pgvector_store.save_chunk_embeddings(
        document_id=document_id, document_title=title, grade=doc["grade"],
        chunks=[{"id": f"{document_id}:{i}", **p} for i, p in enumerate(passages)],
        folder_path=doc.get("folder_path", ""), topics=doc.get("topics") or [],
    )
    return f"OK    {title!r} — {len(passages)} chunk(s)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-grade", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--document-id", action="append", default=[], dest="document_ids")
    parser.add_argument(
        "--progress-file", default="",
        help="Append one line per finished document here, flushed immediately — "
             "written independently of stdout so progress is checkable with a "
             "plain `cat`/`tail` even if whatever launched this process (an SSH "
             "session, a backgrounded shell) never delivers its stdout back.")
    args = parser.parse_args()

    ids = args.document_ids or [c["id"] for c in store.catalogue(args.min_grade)]
    if args.limit:
        ids = ids[:args.limit]
    docs = [d for d in (store.get_document(i) for i in ids) if d]

    progress = open(args.progress_file, "a") if args.progress_file else None

    results = []
    for i, doc in enumerate(docs, 1):
        t0 = time.monotonic()
        try:
            result = _rechunk_one(doc)
        except Exception as exc:
            result = f"FAIL  {doc['title']!r} — {exc!r}"
        results.append(result)
        line = f"[{i}/{len(docs)}] ({time.monotonic() - t0:.1f}s) {result}"
        print(line, flush=True)
        if progress:
            progress.write(line + "\n")
            progress.flush()

    ok = sum(1 for r in results if r.startswith("OK"))
    skip = sum(1 for r in results if r.startswith("SKIP"))
    fail = sum(1 for r in results if r.startswith("FAIL"))
    summary = f"\n{ok} ok, {skip} skipped, {fail} failed, {len(docs)} total"
    print(summary)
    if progress:
        progress.write(summary + "\n")
        progress.close()
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
