# Ingestion

How a source document becomes part of the system. There are three distinct
upload entry points, and only two of them feed the shared knowledge graph —
keeping that distinction straight matters, because the per-client upload path
below is a separate, simpler system that looks similar on the surface but
writes nowhere near Neo4j or pgvector.

## The three entry points

1. **Admin direct upload / staged review** — `app/main.py`'s `/api/sources`,
   the chunked-upload routes, and the staged-source routes (`/api/staged/...`)
   all eventually call `_run_ingest()` in `app/main.py`. This is the path the
   admin Library Studio UI actually uses.
2. **CLI** — `app/cli.py`'s `cmd_ingest` calls `app/ingestion/pipeline.py`'s
   `ingest()`. A dev/ops tool (`python -m app.cli ingest path/to/file`), not
   used by any UI. It duplicates `_run_ingest()`'s pipeline logic rather than
   sharing it (see "Two parallel pipeline implementations" below).
3. **Client/practitioner per-client file upload** — `app/main.py`'s
   `_save_uploaded_file()`, reached from the practitioner's client-record
   "Intake & Files" upload routes. **This is not shared-library ingestion.**
   It writes into a practitioner's own vault (`app/vault.py`): the
   `uploaded_files` table (the file itself, extracted text, AI classification)
   and `client_document_chunks` (chunked + embedded text for per-client RAG
   during a consult). It never touches Neo4j, never calls the Reader to
   produce a source card, and is invisible to every other client's
   consults and to the admin Library. Think of it as "attach this lab PDF to
   this one client's record," not "add this to the knowledge base."

Everything below describes entry points 1 and 2 — the shared-library path —
unless stated otherwise.

## Two parallel pipeline implementations

`app/ingestion/pipeline.py`'s `ingest()` (used only by the CLI) and
`app/main.py`'s `_run_ingest()` (used by every HTTP upload route) implement
the *same* read → chunk → embed → extract-graph → write sequence twice, not
as one shared function. They share the Reader/KG-builder prompts and schemas
(`pipeline.py`'s `READER_SCHEMA`, `read_source()`, `extract_graph()` are
imported and called directly by `_run_ingest()`), but the orchestration glue
— progress callbacks, cancellation checks, privacy/ownership plumbing — is
duplicated. A change to the pipeline shape (e.g. a new write step) has to be
made in both places; `app/main.py`'s pgvector-mirror comment on `_run_ingest`
and `pipeline.py`'s matching comment on `ingest()` both explicitly reference
each other because of a bug this caused (see below).

## Pipeline stages (shared-library path)

For a given source (file, pasted text, or a scraped URL):

1. **Duplicate check.** `store.content_hash()` hashes the joined body text;
   `store.find_by_hash()` rejects an exact re-upload with a 409 and a
   replace-or-discard choice, before any LLM calls run. This is deliberate:
   the Reader is generative, so a duplicate would get a different title,
   summary, and grade each time, and near-impossible to spot later in the
   library.
2. **Chunking.** `store.chunk_pages()` (in `app/graph/store.py`, kind- and
   schema-agnostic) splits the joined pages into passages. Before this runs,
   `ingestion_pipeline.strip_repeated_boilerplate()` drops any line that
   recurs verbatim across a third or more of a multi-page source's pages
   (running headers/footers, copyright lines, slide-template chrome) —
   found live, 2026-11-30, benchmarking the app's answer against plain
   Claude: real retrieved chunks from a slide-deck PDF were full of a
   copyright line repeated once per slide, diluting how much real content
   fit in each chunk's `chunk_size` budget. A no-op for a book-style source
   with few/no repeated pages, so it runs unconditionally for every
   multi-page source rather than only ones detected as "slide decks." Wired
   into every page-chunking call site that handles a real multi-page
   source: the shared-library pipeline (`ingestion/pipeline.py`'s
   `ingest()`), the staged-ingestion review queue's promotion path
   (`main.py`'s `_run_staged_ingest_job`), and per-client vault document
   uploads (`main.py`'s lab-panel/document upload). Not applied to
   single-page text (questionnaire responses) — the length-3-page floor
   already makes it a no-op there.

   **Embedding text differs from stored text.** `ingestion_pipeline.
   chunk_embedding_text(filename, chunk_text, context="")` is what's
   actually handed to `Role.EMBEDDER` — the chunk's own `text` field,
   stored unchanged in both Neo4j and `chunk_embeddings`, never carries
   this. Found live, 2026-11-30, researching recall gaps: a chunk
   embedded alone has no idea what document it's from — "the levels
   were within normal range" is nearly unfindable for a query naming
   the actual test if the chunk itself never repeats that term.

   Two anchors, in order of preference: `context` — a real, LLM-written
   sentence from `generate_chunk_context(document_title, chunk_text)`
   (one `Role.GRAPH_BUILDER` call per chunk, the full version of
   Anthropic's "Contextual Retrieval" technique the zero-cost version
   below was originally deferring for cost) — used whenever it's
   non-empty, since it's strictly better grounding: the model actually
   read the chunk, a filename only guesses. Falls back to the cleaned
   source filename (extension stripped, `_`/`-` turned into spaces, no
   LLM call, known before any call runs) when `context` is empty —
   either because the caller never asked for one, or
   `generate_chunk_context()` itself failed on that chunk (times out,
   bad response — logged and swallowed, never fails the ingest).

   Wired into `ingest()`'s main library path and `scripts/
   reingest_library.py` — one context blurb generated per chunk,
   concurrently (`ThreadPoolExecutor(max_workers=8)`, same pattern and
   cost reasoning as the per-passage graph extraction below). NOT wired
   into the two per-client vault document-upload paths in `main.py`
   (lab-panel/document upload, questionnaire-response embed) — those
   stay filename-only on purpose: interactive, latency-sensitive, one
   client's own files rather than the shared library, where one more
   LLM call per chunk isn't worth the added upload latency. Only
   affects a chunk's embedding at the moment it's computed — a document
   already ingested needs re-ingesting to pick this up; nothing
   recomputes an embedding after the fact.

   **Re-ingesting an existing document in place.** `store.
   rechunk_document(document_id, passages, entities_per_passage,
   relationships)` replaces a document's Chunk subgraph (and whatever
   caller mirrors into `chunk_embeddings`) under its existing
   `document_id` — title, grade, folder, privacy, owner, topics all
   untouched. This is deliberately NOT the existing "replace a
   document" upload path (`_ingest_pages` with `replaces=`, which calls
   `store.ingest_document()`): that path always mints a brand-new
   `document_id`, which would orphan every past consult/library-chat
   citation of the old one — fine for a genuinely new revision a
   practitioner deliberately uploads, wrong for a maintenance pass over
   the whole library. `scripts/reingest_library.py` uses
   `rechunk_document()` to apply a chunking/embedding fix (e.g. the two
   above) to every already-ingested document: re-extracts each
   document's archived original file (`app/originals.py`), re-chunks,
   re-embeds, re-runs knowledge-graph extraction per passage (skipping
   it would leave deep_research with no entities for that document), and
   re-mirrors into pgvector. Needs a document's original file archived
   to run at all — one with none is skipped and reported, never guessed
   at from its lossy stored `body` text.
3. **Reader call → source card.** `read_source()` in
   `app/ingestion/pipeline.py` sends a bounded sample of the text (see
   `_reader_sample()` — beginning + middle + end, not a head-truncate, so a
   long document isn't graded on its intro alone) to `Role.READER`, which
   returns a JSON "source card": `title`, `summary`, `topics` (1-4),
   `suggested_grade` (1-10), `author`, `published`, `reference`,
   `suggested_folder`, and `doc_type` (one of `store.DOC_TYPES`).
4. **Domain-mindful classification.** This is the one part of the Reader
   call worth calling out separately. Marketing/administrative material used
   to leak clinical specialty tags (an LLM hallucinating "integrative
   medicine" onto a clinic brochure because a clinic is mentioned). The fix
   is two-layered:
   - The Reader's own system prompt (`READER_SYSTEM`) instructs it to set
     `doc_type` to `marketing` or `administrative` when applicable, grade
     marketing material low (1-3), and never apply clinical tags to it.
   - `read_source()` then **post-processes** the model's own output rather
     than trusting it outright: if `doc_type` is `marketing`/`administrative`
     (or the title/summary/filename contain marketing keywords), it strips
     any topic in `DISALLOWED_CLINICAL_TAGS_FOR_NON_CLINICAL` (umbrella terms
     like "integrative medicine", "healthcare", "wellness"), force-caps the
     grade at 3 for marketing, and injects a `marketing`/`administrative`
     topic if nothing like it survived.
   - At the per-passage knowledge-graph extraction step (next), the same
     discipline applies again: `KG_BUILDER_SYSTEM` instructs an empty
     `{"entities": [], "relationships": []}` for any passage that's
     marketing/administrative/conversational, and `extract_graph()` filters
     out anything in `DISALLOWED_GENERIC_ENTITIES` (clinic/business names,
     generic specialties, "patient", "treatment", etc.) regardless of what
     the model returned.

   `specs/v15/15-domain-mindful-tag-and-concept-extraction.md` has the
   detailed history of why this was built; the schemas/filters above in
   `app/ingestion/pipeline.py` are the current, live behavior.
5. **Embedding.** `Role.EMBEDDER` embeds each passage's text (one embedding
   per chunk). In `_run_ingest()`, embedding failure is the one step that
   *does* fail the whole ingest (surfaced as a 502) — unlike graph
   extraction, a document with no embeddings is invisible to seed search
   entirely, so there's no point writing it half-done.
6. **Knowledge-graph extraction.** `extract_graph()` runs once per passage
   (concurrently, `ThreadPoolExecutor(max_workers=8)`) against
   `Role.GRAPH_BUILDER`, returning clinical entities (`Condition`,
   `Medication`, `Symptom`, `LabFinding`, `Procedure`, `AnatomicalSite`, or
   another specific category the model invents — `SUGGESTED_ENTITY_TYPES` is
   guidance, not an enforced enum) and relationships between them (`TREATS`,
   `CAUSES`, etc., same open-but-guided shape). This step is additive and
   best-effort per passage: a single passage's extraction failure is caught
   and logged, never aborting the whole document or discarding other
   passages' already-extracted entities.
7. **The write.** `store.ingest_document()` performs one write that lands the
   `Document` node, its `Chunk` nodes, and the extracted `Entity`/relationship
   graph into Neo4j together, keyed by the content hash for idempotency.
8. **The pgvector mirror.** Immediately after the Neo4j write,
   `pgvector_store.save_chunk_embeddings()` mirrors the same chunk text,
   embeddings, grade, folder, and topics into Postgres/pgvector under the
   same chunk ids (`f"{document_id}:{i}"`). This is the store General Lookup
   (the fast-RAG retrieval path) actually queries — Neo4j alone is only
   visible to Deep Research/traversal. The mirror write is wrapped in its
   own try/except and only logged on failure, never raised: Neo4j is the
   source of truth, and a document that's searchable via Deep Research but
   briefly missing from General Lookup is a smaller problem than losing the
   ingest outright.

   **Current state, both paths now correct.** Until recently, the CLI path
   (`app/ingestion/pipeline.py`'s `ingest()`) never did this mirror at all —
   only `_run_ingest()` (the web path) did. Any document ingested via the CLI
   landed in Neo4j (visible to Deep Research) but was permanently invisible
   to General Lookup, silently. `specs/v16/01-retrieval-recall-and-answer-
   availability.md` has the investigation; `ingest()` now mirrors identically
   to `_run_ingest()`. Confirmed against production data that this
   historical gap never actually affected production (production's library
   was built entirely through the web path), but the bug was real and is
   fixed as of the current code.

Reader and chunk+embed run concurrently (a `ThreadPoolExecutor`), not in
series — the Reader's result is only consumed once writing starts, so there
was no reason to block chunking/embedding on it.

## Staged ingestion review queue

Rather than ingesting immediately on upload, the admin Library UI stages a
file or pasted text first (`POST /api/staged`, or the chunked-upload
`.../stage` route): pages are extracted but no Reader call and no Neo4j write
happen yet. Staged items can pile up, and the admin promotes a chosen subset
with `POST /api/staged/{id}/ingest` (or a batch route).

Promotion (`_promote_staged_async()` in `app/main.py`) runs the same
synchronous duplicate check instantly (so a double-click on an exact
duplicate still gets a 409, not a job that silently succeeds into a
redundant copy), then hands the slow remainder — Reader, chunking, embedding,
graph extraction, write — to a concurrency-capped ingestion queue
(`app/ingestion/queue.py`, replacing unbounded `BackgroundTasks` to avoid an
OOM risk) and returns a job id immediately. A client polls
`core_store.get_ingestion_job()` to watch the job move through
`on_progress()` steps (`reading`, `chunking`, `embedding`,
`extracting_graph`, `writing`).

When a staged document's ingestion job finishes, the admin Library UI
(`web/src/routes/(admin)/admin/library/+page.svelte`) adds it to a pending
placement queue and opens a confirmation dialog: the admin picks a
destination folder (suggested from upload context, then the Reader's
`suggested_folder`, then keyword matching, then library root) and confirms
or edits the AI-suggested tags before the document is considered "placed."
Closing the dialog without deciding leaves a persistent toolbar notification
with a count badge; multiple finishing jobs append to the same dialog in
real time rather than resetting it. `specs/v15/05` and `specs/v15/12` have
the full UI detail — it's unchanged in current code.

## Cancelling an in-flight ingestion

A running or queued ingestion job can be stopped
(`POST /api/staged/{staged_id}/stop`, or `DELETE` to stop-and-remove; the
practitioner personal-library counterparts are
`/api/me/knowledge/stage/{staged_id}/stop` and the matching `DELETE`).
Cancellation is checked at multiple points inside `_run_ingest()` via the
`pre_write_check` callback — before the embedding step, after chunking,
during the per-passage graph-extraction loop (each iteration checks and, if
cancelled, calls `.cancel()` on the remaining futures), and immediately
before the Neo4j write. This means a cancellation lands promptly rather than
only being checked once at job start — a multi-minute job on a large document
can be stopped mid-flight without wasting the rest of its LLM calls.

## Grading

`grade` (1-10, Reader-suggested via `suggested_grade`, admin-adjustable via
`PATCH`/`regrade`) is a **trust and sort signal only** — never a retrieval
gate. This is a system-wide, deliberate policy: `seed_search.seed()`,
`pgvector_store.search()`, and `general_lookup.lookup()` all accept a
`min_grade` parameter but only use it to *order* results (or in the case of
general_lookup, not filter at all) — none of them exclude a low-grade chunk
from being retrieved. The one historical exception was Turbo mode
(`app/reasoning/turbo.py`'s `list_accessible_titles()`), which used to call
`store.catalogue(min_grade)` and genuinely excluded low-grade documents'
titles from the lightweight "what does the library cover" context it gives
the model before it drafts an answer. This has been fixed (confirmed in the
code's own dated comment) — it now calls `store.catalogue(1)`, i.e.
everything, consistent with every other retrieval path. A bare document
title carries no content that would need gating in the first place.

Marketing/administrative documents are additionally grade-capped at
ingestion time (see classification above) — that's a one-time write-time
decision by the Reader pipeline, not a retrieval-time gate.

## Document privacy

A document can be `is_private` (set at ingestion for a practitioner's own
upload — see below — or toggled later by an admin via
`store.set_private()`/`set_folder_private()`). A private document is
invisible to every practitioner who hasn't been explicitly granted access:
`core_store.get_accessible_document_ids(practitioner_id)` returns the set of
document ids a practitioner has an explicit grant for
(`document_access` table, managed via `core_store.get_document_access()` /
`set_document_access()`), and every caller that filters a document list
(`me_knowledge()`, `me_knowledge_scopes()`, Turbo mode's title list, every
retrieval path) applies the same pattern:
`not doc.is_private or doc.id in accessible_private_ids`.

A practitioner uploading through the admin-permitted upload routes while
`owner_practitioner_id` is set gets their document written with
`is_private=True` and `folder_path=""` (never nudged into the shared
library's folder taxonomy — a one-practitioner document has no reason to
share shelves with the general corpus), and `_run_ingest()` automatically
calls `core_store.set_document_access()` to grant that practitioner access to
their own upload — the same grant an admin's manual "grant editor access"
dialog would create.

## Relink and consolidate maintenance

Two admin-triggered graph-maintenance operations, both long-running and both
streamable via Server-Sent Events (`?stream=true`, or an `Accept:
text/event-stream` header) with a synchronous JSON fallback otherwise:

- **`POST /api/relink`** — re-extracts and re-links passages for documents
  whose graph connections may have gone stale (passages processed
  concurrently, `ThreadPoolExecutor(max_workers=8)`).
- **`POST /api/consolidate`** — `ingestion_pipeline.suggest_entity_merges()`
  asks `Role.CHECKER` (a single batched call over the whole entity-name
  index, not a per-ingest call — this is deliberately a quality-sensitive,
  low-volume operation) which existing Entity names are the same clinical
  idea written differently (an abbreviation, a synonym, a plural). Only
  genuine synonyms are merged — the prompt explicitly forbids grouping
  "related but distinct" entities, since merging those would make the graph
  assert two different clinical things are identical.

Both report progress via `GET /api/maintenance/status` (so a reloaded page
can reattach to an already-running job) and can be stopped via
`POST /api/maintenance/stop`. `specs/v15/16` has the SSE/UI wiring in detail;
current code matches it.

## Uncertain / worth double-checking in final assembly

- The CLI path (`app/cli.py` → `app/ingestion/pipeline.py`) and the HTTP path
  (`app/main.py`'s `_run_ingest`) are genuinely two separate implementations
  of the same pipeline, not one shared function with two callers — I've
  described this as current architecture, not a bug, but it's worth the
  assembly pass confirming no third variant exists elsewhere (e.g. a scraper
  path) that could drift the same way the CLI path already did once.
- I did not find a scraper/URL-ingest code path in the files I read (`kind`
  accepts a `scraped_url`-shaped value and `extract_article()` exists in
  `pipeline.py` for stripping chrome from scraped pages), but I did not trace
  the actual `/api/scrape` route end-to-end — if another agent is covering
  web-scraping ingestion specifically, it should verify `extract_article()`'s
  caller rather than relying on this doc.
