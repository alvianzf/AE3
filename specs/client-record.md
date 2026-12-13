# Client Record

Everything about a client's clinical data outside the consult/chat
pipeline itself: the vault's `record_entries` timeline, AI document
understanding for uploads, the living lab-trend projection, the unified
Record tab that renders all of it, and the Consult Draft Editor's saved
documents. See `specs/retrieval-and-consult.md` for how this data feeds
retrieval (`app/patient/context.py`).

## Technical Specs

- **Isolation**: one Postgres schema per Pro practitioner (`vault_<id>`,
  `app/db.py`'s `vault_schema_name()`/`vault_connection()`) — every
  table in this domain lives inside that schema, not the shared core
  store, so one practitioner's clients' clinical data is never in the
  same table as another's. `ensure_schema()`/`ensure_schema_by_name()`
  (`app/vault.py`) apply the DDL idempotently, the latter used by
  `app/main.py`'s boot-time repair loop for a vault schema whose owning
  practitioner row is missing/stale.
- **Write paths**: `app/main.py`'s `_save_uploaded_file()` (shared by
  direct upload, the chunked-upload complete step, and `POST /api/me/consult/upload`
  when a Consult upload is classified as `client` data) is the single
  entry point that turns an uploaded file into a `record_entries` row;
  `POST /api/me/clients/{client_id}/entries` is the manual-entry path.
  See `specs/api-specs.md` for both routes' full request/response shape.
- **Background classification**: `app/reasoning/document_insights.py`'s
  `classify_document()` (one `Role.CHECKER` call) and `app/reasoning/
  clinical_state.py`'s `extract_lab_markers()`/`update_lab_state()` (one
  `Role.CHECKER` call) both run via `app/main.py`'s `BackgroundTasks`,
  scheduled from `_save_uploaded_file()`, never inline in the upload
  request — an upload's HTTP response never waits on an LLM call.
- **Full-record & lab retrieval in Consult**: `app/patient/context.py`
  loads all `lab` entries, structured `client_clinical_state` markers
  (`vault.get_clinical_state()`), full questionnaire answers, and the
  complete `extracted_text` of every `extraction_status == "done"`
  uploaded file (`load_relevant_documents()`), rather than truncating to
  400-char headers or filtering out passages via top-k vector search.
  (`client_document_chunks` is still populated best-effort at upload time.)
- **Consult Draft Editor**: `reasoner.generate_session_document()`
  (`app/reasoning/reasoner.py`) is the one generation path, called from
  two different places (`_auto_draft_session_documents()` at session
  start, `me_draft_document` for practitioner-triggered "Ask AI")  with
  different downstream handling — see the "Consult Draft Editor" section
  below for why. `app/pdf_tidy.py` + `playwright`-driven headless
  Chromium render the PDF export.

## Functional Requirements

- Every successfully-extracted uploaded file produces exactly one
  `record_entries` row (`kind="lab"` or `kind="document"`), not just
  lab-classified ones; a file whose extraction fails still produces a
  minimal `document` entry so the upload stays visible in Record.
- `session_summary`-kind entries can only be written by
  `_summarize_and_save_session`/`reasoner.summarize_session` — the
  manual add-entry form and `get_patient_context()`'s retrieval-shaping
  context both explicitly exclude this kind.
- Deleting a `document`-kind entry (`vault.delete_entry()`) must also
  delete the backing file's bytes, its `client_document_chunks` rows,
  and its `uploaded_files` row — no orphaned, still-downloadable file
  left behind.
- A `lab` entry's marker extraction (`update_lab_state`) must run
  against the entry's full text, never the 400-char excerpt stored as
  the record-entry pointer, since a whole panel's later markers would
  otherwise be cut off.
- `client_clinical_state` is disposable and rebuildable — `record_
  entries` is always the source of truth. `scripts/
  reconcile_clinical_state.py`'s from-scratch rebuild must never write
  anything; a mismatch against the live table is reported, not
  auto-corrected, so a drift is caught by a human rather than silently
  papered over.
- One `clinician_note` and one `client_report` document exist per
  session (`UNIQUE(session_id, kind)`) — never more than one of each.
  A genuine `draft` → `final` transition (not an autosave that happens
  to land while already final) must trigger `clinical_patterns.
  extract_and_save_patterns()`.
- `me_draft_document`'s streamed draft must never be saved directly to
  `session_documents` — its text still carries raw `[N]` citation
  markers that only the TipTap editor (client-side) resolves before the
  normal `PUT` save path runs.

## Non-Functional Requirements

- **Privacy**: clinical data physically isolated per practitioner at
  the schema level (`vault_<id>`), not just row-level filtering — a
  query against the wrong vault schema simply has no rows to leak,
  rather than relying on every call site remembering a `WHERE
  practitioner_id = ...` clause.
- **Reliability**: both background AI calls (`classify_document()`,
  `update_lab_state()`/`extract_lab_markers()`) never raise past their
  own boundary — a failure leaves `ai_doc_type NULL` or
  `client_clinical_state` unchanged (stale, not corrupted), and the
  underlying `record_entries` row is written either way. Extraction
  failure on upload never blocks the upload itself.
- **Performance**: `GET /api/me/clients/{client_id}/record` is one
  combined server-side join (`vault.get_client_record()`) rather than
  the frontend firing three separate requests and merging client-side.
  PDF export caches its Claude-tidied HTML (`session_documents.
  pdf_html`/`pdf_source_hash`, keyed by a hash of `content`) so an
  unchanged document never re-spends a Claude call on repeat downloads.
- **Consistency**: `client_clinical_state`'s trend computation
  (`_compute_trend()`) uses a tolerance of 2% of the prior value or
  0.01 absolute, whichever is larger, specifically to avoid reporting
  measurement noise as a real rising/falling trend.

## Data Model

All tables below live in each practitioner's own `vault_<id>` Postgres
schema (`app/vault.py`'s `_SCHEMA_DDL`/`_vector_schema_ddl()`).

- **`record_entries`**: `id, client_id, kind, content, created_at,
  session_id`. Indexed on `(client_id, created_at)`.
- **`client_clinical_state`**: `id, client_id, label, display_label,
  value, unit, reference_range, flag, trend, valid_from, valid_to,
  source_entry_id, created_at`. Indexed on `(client_id, label) WHERE
  valid_to IS NULL` (the "current value" partial index).
- **`session_documents`**: `id, session_id, client_id, kind, status,
  content, updated_at, pdf_html, pdf_source_hash`. `UNIQUE(session_id,
  kind)`. Indexed on `(client_id, updated_at)`.
- **`session_assets`**: `id, session_id, client_id, filename,
  created_at`. Indexed on `session_id`.
- **`uploaded_files`**: `id, client_id, original_name, media_type,
  storage_path, uploaded_at, extracted_text, extraction_status,
  category, ai_doc_type, ai_summary, ai_highlights_json,
  ai_classified_at, record_entry_id`. Indexed on `(client_id,
  uploaded_at)`.
- **`client_document_chunks`** (pgvector): `id, client_id, file_id,
  file_name, chunk_index, text, embedding vector(cfg.
  embedding_dimensions)`. Indexed on `client_id`.
- **`intake_notes`**: `client_id, theme, note, updated_at` —
  `PRIMARY KEY (client_id, theme)`.
- **`wearable_connections`** / **`wearable_data_points`**: present in
  the schema (`id/client_id/provider/status/connected_at` and
  `id/client_id/provider/metric/value/recorded_at` respectively) but no
  live write/read path was found reachable from `main.py` or the
  frontend in this pass — treat as not-yet-wired schema, not a live
  feature, until verified otherwise.

## `record_entries` (`app/vault.py`)

Every per-practitioner vault (one Postgres schema per Pro practitioner,
`vault_<id>`, via `app/db.py`'s `vault_connection()`) has a
`record_entries` table: `id, client_id, kind, content, created_at,
session_id`. `kind` is one of `vault.KINDS`:

```
("lab", "history", "note", "session_summary", "condition", "medication",
 "protocol", "document")
```

- **lab** — a lab/test result, free text (sometimes a whole pasted
  panel in one entry).
- **condition** / **medication** — added alongside `app/patient/context.py`
  so retrieval-time patient context can distinguish an active condition
  from a current medication, which the older `history`/`note` kinds
  never did.
- **protocol** — a client-specific clinical protocol staged at the
  practitioner's discretion.
- **history** / **note** — the original, undifferentiated kinds. Entries
  recorded before `condition`/`medication` existed stay filed here
  permanently; there's no backfill migration, and
  `get_patient_context()` has a documented fallback (`legacy_notes`)
  rather than guessing which bucket an old entry belongs in.
- **session_summary** — written only by the Summariser
  (`_summarize_and_save_session` in `main.py`, wrapping
  `reasoner.summarize_session`), never by hand — the manual "add entry"
  form explicitly excludes it (`_RECORD_ENTRY_KINDS` in `main.py`) so a
  practitioner can't author a "summary" entry and have it silently
  treated as a real AI-written one. Also excluded from
  `get_patient_context()`'s retrieval-shaping context and from
  `vault.list_entries()` — a past AI answer is consult history, not
  patient baseline data.
- **document** — added for the Record redesign. **Every successfully
  extracted uploaded file now gets one of these automatically**, not
  just lab-classified ones (a recent change — previously a non-lab
  upload was invisible in Record, only ever showing up in a separate
  flat file list). Also excluded from the manual add-entry form
  (`_RECORD_ENTRY_KINDS`) — upload-only.

### How entries get created

1. **Manual form** — `POST /api/me/clients/{client_id}/entries`
   (`RecordEntryIn{kind, content}`), restricted to `_RECORD_ENTRY_KINDS`
   (every kind except `session_summary` and `document`). Adding a `lab`
   entry this way also schedules `clinical_state.update_lab_state` as a
   background task (see "Living clinical state" below).

2. **Auto from any uploaded document** — `app/main.py`'s
   `_save_uploaded_file()` (shared by the direct-upload route
   `POST /api/me/clients/{client_id}/files` and the chunked-upload
   complete step) is the single place a file becomes a record entry:
   - The file's text is extracted synchronously, using the same
     PDF/scanned-PDF-OCR/.docx/image pipeline the shared library uses
     (`_extract_pages`/`_extract_pages_from_path`). Extraction failing
     never blocks the upload — the file stays a valid attachment even
     if unreadable.
   - A cheap keyword heuristic, `_looks_like_lab_result()`, decides
     `category` ("lab" vs "document") from the extracted text — looking
     for lab vocabulary (units, "reference range", "specimen",
     "collected", etc.); two independent hits required (one alone is too
     easy for an ordinary document to trip).
   - If extraction succeeded, the file is chunked and embedded into
     `client_document_chunks` (per-client pgvector table, same reasoning
     as the shared library's chunking: a long-term client's years of
     lab panels can't be dumped whole into every prompt).
   - **If `category == "lab"`**: a `lab` record entry is created with a
     short excerpt (400 chars) as a pointer, `clinical_state.update_lab_state`
     is scheduled against the *full* extracted text (not the excerpt —
     a whole panel's markers would otherwise be cut off), and
     `document_insights.classify_document` is scheduled.
   - **Otherwise** (any other successfully-extracted file): a `document`
     record entry is created the same way, and `classify_document` is
     scheduled — this is the "every upload now creates its own Record
     entry" behavior.
   - **If extraction failed outright**: a minimal `document` entry is
     still created ("`{filename}` (could not be read automatically)")
     so the upload is at least visible in Record, with no AI content.
   - `vault.link_uploaded_file_to_entry()` records which
     `record_entries` row (`document` or `lab`) each `uploaded_files` row
     is represented by (`uploaded_files.record_entry_id`), the reverse
     direction of `client_clinical_state.source_entry_id`. Deliberately
     plain `TEXT` with no FK: `delete_client()`/`delete_entry()` delete
     `record_entries` before `uploaded_files`, so an FK here would break
     that ordering.

Deleting a `document`-kind entry (`vault.delete_entry()`) also deletes
the backing uploaded file's bytes, its `client_document_chunks` rows,
and its `uploaded_files` row — a `document` entry *is* the upload, as
far as the Record tab is concerned; deleting it from Record must not
leave an orphaned, still-downloadable file that no longer shows up
anywhere.

## AI document understanding (`app/reasoning/document_insights.py`)

Every uploaded file is classified in the background, after the file and
its `record_entries` row are already saved (`app/main.py`'s
`BackgroundTasks`, scheduled from `_save_uploaded_file()` above) — never
inline in the upload request.

`classify_document(practitioner_id, client_id, file_id, extracted_text,
filename)` makes one `Role.CHECKER` `chat_json` call
(`CLASSIFY_DOCUMENT_SYSTEM`/`CLASSIFY_DOCUMENT_SCHEMA`) against a
Reader-style sample of the text (`_reader_sample`, reused from
`app/ingestion/pipeline.py`), producing:

- **`doc_type`** — one of `DOC_TYPES = ("lab_result", "imaging_report",
  "clinical_note", "prescription", "intake_form", "insurance",
  "referral", "other")`. Deliberately its **own taxonomy**, not a reuse
  of the shared-library Reader's `doc_type` — that one classifies
  library documents into folder/topic terms meant for retrieval scoping;
  a client's own upload needs a clinical-record taxonomy instead.
- **`summary`** — 1-2 sentences on what the document is and covers.
- **`highlights`** — 0-5 short items, each `{text, severity}` where
  `severity` is `"flag"` (abnormal or needs attention) or `"info"`
  (routine but noteworthy). The prompt explicitly forbids inferring a
  diagnosis/risk/interpretation not stated in the text.

Results are written via `vault.save_document_insights()` into four
`uploaded_files` columns: `ai_doc_type`, `ai_summary`,
`ai_highlights_json`, `ai_classified_at`. **Never raises** — a failed
classification just leaves `ai_doc_type` `NULL`, which the UI must
render as "processing"/"unavailable," never as a broken upload (the
`+page.svelte` client page follows this: `DOC_TYPE_LABELS` falls back to
"Processing…" when `ai_doc_type` is unset).

## Living clinical state / lab trends (`app/reasoning/clinical_state.py`, `client_clinical_state`)

A bi-temporal projection of lab-marker values, so a consult's opening
briefing can read an already-current trend ("ferritin falling for 4
tests") instead of an LLM re-deriving it from raw `record_entries` on
every consult. **Disposable and rebuildable by design** —
`record_entries` stays the sole source of truth; this table is a cache
over it.

- **`client_clinical_state`** (`app/vault.py` DDL): `id, client_id,
  label, display_label, value, unit, reference_range, flag, trend,
  valid_from, valid_to, source_entry_id, created_at`. `label` is
  `canon()`-normalized (`app/graph/store.py`'s existing clinical-term
  canonicalizer, reused rather than reinvented — it already resolves
  "serum ferritin" → "ferritin"-style aliasing) so the same marker
  reported under slightly different wording across lab reports still
  tracks as one trend. `display_label` keeps the original wording for
  display. A row with `valid_to IS NULL` is the current value for that
  marker; an update closes the old row (`valid_to = now`) and inserts a
  new one — full bi-temporal history, not an overwrite.

- **Extraction** — `clinical_state.extract_lab_markers(content)`: one
  `Role.CHECKER` `chat_json` call (`EXTRACT_MARKERS_SYSTEM`/
  `EXTRACT_MARKERS_SCHEMA`) pulling every distinct marker out of a
  free-text lab entry (which may be a single value or a whole
  multi-marker panel in one block). `flag` ("high"/"low"/"in_range"/
  "unknown") is judged only from a reference range actually present in
  the text — the model is told never to guess a normal range from
  general medical knowledge; if the text states its own flag (an
  asterisk, "(L)"), that wins over the model's own range comparison.

- **`update_lab_state(practitioner_id, client_id, entry)`** — the
  background entry point, called after any `lab` entry is saved (manual
  or auto-from-upload). Runs `extract_lab_markers`, then
  `apply_functional_flags(markers, practitioner_id=practitioner_id)` which
  looks up functional/optimal ranges in the Knowledge Base (`pgvector_store`)
  and evaluates `flag` strictly against KB functional ranges (marking
  markers without a KB functional range as `unknown` with an empty
  `reference_range` rather than flagging against conventional lab ranges),
  then `vault.upsert_clinical_state_marker()` per marker (which computes
  `trend` via `_compute_trend()` — rising/falling/stable, tolerance 2%
  of the prior value or 0.01 absolute, whichever is larger, to avoid
  calling noise a trend). **Never raises** — a failed extraction leaves
  `client_clinical_state` exactly as it was (stale but honest), never
  corrupted; the raw entry is unaffected either way.
  In the client Record UI (`clients/[id]/+page.svelte`) and PDF export
  (`me_download_document_pdf`), only flagged biomarkers are shown so
  unflagged/irrelevant rows do not clutter the view.
  `me_download_document_pdf` also renders a top **Consultation Summary Table**
  (`Date`, `Client`, `Consultation Topic`, `Practitioner`) and a footer
  medical disclaimer (*not medical advice*).

- **Reading it**: `vault.get_clinical_state()` (current markers),
  `vault.clinical_state_as_of(cutoff)` (point-in-time, used by
  `get_patient_history_up_to()` so a past session's reconstructed
  briefing can't silently pick up a marker recorded after that consult),
  and `vault.get_client_record()` (current markers, for the Record tab).

- **`scripts/reconcile_clinical_state.py`** — a manual drift-detection
  tool, **not wired into the app** (no in-process scheduler exists;
  standing one up solely for this would be premature infrastructure —
  meant to run via an external cron the team sets up outside this repo).
  `rebuild_from_scratch()` re-runs `extract_lab_markers` over every raw
  `lab` entry for a client, in chronological order, and the script diffs
  that from-scratch rebuild against what `client_clinical_state`
  currently holds — a mismatch means the incremental background path
  drifted from the raw source of truth, which the design treats as
  non-negotiable to catch before a practitioner sees a wrong trend. It
  never writes anything, only reports.

## The unified Record tab

`web/src/routes/(practitioner)/practitioner/clients/[id]/+page.svelte`
is the client detail page. It has **3 tabs** — Overview, Record,
Sessions — not 4; "Intake Links" was recently folded into Overview
after practitioners found "Overview" (intake answers) and "Intake
Links" (sending/managing those links) read as two unrelated
destinations despite both being about the client's intake. The current
split (per the file's own comment): Overview ("what do I know about
them, how do I get more"), Record ("their full clinical picture"),
Sessions ("my consult history with them").

- **Overview** — the questionnaire response (`data.intake.response`,
  rendered per-question including a `repeater` input type as a table),
  practitioner notes per intake theme (`data.intake.notes`), and the
  intake-links management UI (send a questionnaire, get an upload link)
  that used to be its own tab.
- **Record** — the categorized, unified timeline. Entries are grouped
  by `KIND_TO_CATEGORY` into `CATEGORY_LABELS`:
  - `lab` → **Labs & Trends**
  - `condition` → **Conditions**
  - `medication` → **Medications**
  - `protocol` → **Protocols**
  - `document`, `note`, `history` → **Documents & Notes** (the two
    legacy kinds group here since none of the three carry structured
    clinical meaning on their own)

  in `CATEGORY_ORDER = ['lab', 'condition', 'medication', 'protocol',
  'documents']`. A Record entry backed by an upload shows a chip for its
  AI `doc_type` (via `DOC_TYPE_LABELS`, falling back to "Processing…"
  when not yet classified) and the lab-trend panel renders each current
  marker with a trend arrow (`↑`/`↓`/`→`) and a tone (warn for
  high/low, ok for in_range, neutral otherwise).
- **Sessions** — consult history, with each session's own generated
  documents (`documentsBySession`, grouped by `session_id`) shown inline
  under it rather than in a separate top-level "Documents" tab (that tab
  used to exist and was just this same list with an extra click).

The Record tab is backed by **`GET /api/me/clients/{client_id}/record`**
(`app/main.py`'s `me_get_client_record` → `vault.get_client_record()`) —
a single combined endpoint assembled server-side rather than the
frontend separately merging `/entries` + `/files` + clinical state.
`get_client_record()` returns `{"entries": [...], "clinical_state":
[...]}`, where each entry carries a `"file"` sub-dict (AI
doc_type/summary/highlights, plus enough to link to the file) when it's
backed by an upload (joined via `uploaded_files.record_entry_id`). The
older single-purpose routes (`GET /entries`, `GET /files`) stay in place
for callers that only need one slice (e.g. a raw file-download link).
File uploads on the client page (`reloadRecord()`) refetch this combined
endpoint after an upload completes, since the AI classification lands a
few seconds later than the upload itself.

## Consult Draft Editor / session documents

- **Kinds**: `vault.DOCUMENT_KINDS = ("clinician_note", "client_report")`
  — one of each per session (`session_documents`, `UNIQUE(session_id,
  kind)`), each with its own `status` (`draft`/`final`) and `content`
  (saved as the TipTap editor's resolved HTML, not markdown).
- **`save_document()`/`get_document()`** (`app/vault.py`) — plain
  upsert/read. `PUT /api/me/clients/{client_id}/sessions/{session_id}/documents/{kind}`
  is the one place content is normally written: a genuine `draft` →
  `final` transition (not an autosave that happens to land while already
  final) also triggers `clinical_patterns.extract_and_save_patterns()`
  (best-effort — see `specs/retrieval-and-consult.md`'s "Clinical
  patterns" section) so the pooled pattern library grows from finalized
  documents only.
- **Auto-draft at session start** — `_auto_draft_session_documents()`
  (`app/main.py`), run as a background task from both session-creation
  paths (the explicit "Start session" route and the implicit
  first-question-in-`me_consult` path). Drafts both document kinds
  immediately from the client's existing record alone (zero consult
  turns exist yet), via `reasoner.generate_session_document(kind,
  turns=[], patient_context_text=..., patient_history_text=...)`, so a
  practitioner opening a brand-new session finds a real starting draft
  instead of a blank editor. Because there are no turns yet, there are
  no citation markers to resolve — this path converts the plain markdown
  straight to HTML itself via a small bespoke `_markdown_lite_to_html()`
  converter (deliberately not a general markdown library — its only
  input is this app's own constrained prompt output: headings,
  bullet/numbered lists, bold, plain paragraphs) and saves directly.
  This is the **one** document-saving path that bypasses the normal
  editor round-trip, because there's no practitioner interaction to
  attach it to. Best-effort per kind — one failing must not block the
  other or surface as a failure of "start session" itself.
- **`POST /api/me/clients/{client_id}/sessions/{session_id}/documents/{kind}/draft`**
  (`me_draft_document`) — the practitioner-triggered "Ask AI" draft/
  redraft action, streamed the same SSE shape as consult
  (`agent_start`/`agent_done`/`result`/`error`). Calls
  `reasoner.generate_session_document()` with the session's real turns,
  the prior document content (if any), an optional free-text
  instruction, the pooled clinical-pattern context, and — a recent fix —
  `patient_context_text` and `patient_history_text` (capped at `6_000`
  chars via `format_deterministic_consult_summary(get_patient_history_up_to(...))`).
  The draft is then checked with `llm_checker.check()` against `sources`,
  `patient_context_text`, `patient_history_text`, and the session's own
  consult `turns`, followed by `_strip_unsupported()` (which also cleans
  empty bullet/numbered markers) and `reasoner.strip_empty_headings()`
  before the `result` event ships. In the Consult UI
  (`consult/+page.svelte` and `DocumentPane.svelte`), `autoRedraftBothDocuments()`
  runs sequentially (`clinician_note` then `client_report`) after each
  answered consult turn (skipping dirty or `final` documents), while
  `DocumentPane` surfaces a spinner + progress bar (`isDrafting`) and
  keeps **Update from chat** / **Regenerate** and **Ask AI** clickable.
  This route **deliberately does not call `vault.save_document()`** — the
  draft text still has raw `[1]`-style markers; the TipTap editor
  resolves those against the returned `sources` list client-side and
  saves through the normal `PUT` endpoint, so there's exactly one place
  content lands in `session_documents` in a shape different from what
  the editor itself produced (the auto-draft path above).
- **PDF export** — `GET /api/me/clients/{client_id}/sessions/{session_id}/documents/{kind}/pdf`.
  Tidies the saved HTML via Claude (`app/pdf_tidy.py`, cached in
  `session_documents.pdf_html`/`pdf_source_hash` keyed by a hash of
  `content`, so an unchanged document doesn't re-spend a Claude call on
  every repeat download), then renders through headless Chromium
  (`playwright`) with a practitioner-letterhead header/footer repeated on
  every page.
- **Citation resolution for saved documents** — handled by
  `web/src/lib/markdown.ts`'s `resolveCitationsForDocument()`, a
  **different renderer** from the live-chat `renderAnswerHtml()`. See
  `specs/retrieval-and-consult.md`'s "Citation rendering" section for
  the full comparison; in short, a saved document bakes citations in as
  numbered `<sup class="cite" data-locator="..." data-doc-id="...">`
  superscripts with a References list appended, rather than live
  title-chip buttons.

## Intake response display

A client's submitted questionnaire response shows up in the **Overview**
tab of the client detail page (not Record): `data.intake.response`
(loaded server-side from `GET /api/me/clients/{client_id}/intake`, which
also marks it viewed via `vault.mark_intake_viewed()` and clears the
client-list "unviewed intake" badge). Rendered per-question, skipping
any `input_type === "info"` question (display-only content, nothing to
answer), with a `repeater` question rendered as a table of its `columns`
and a plain question rendered via `formatAnswer()`. Practitioner notes
per intake theme (`intake_notes`, keyed by `theme`) render underneath as
a "Notes" section when any exist.

## Open items / things to double-check in the final assembly pass

- I did not read `app/main.py`'s intake-link creation/upload-link routes
  in full (only the client-detail-page frontend's calls into them) —
  if another domain doc needs the server-side intake-link token/
  `intake_link_directory` mechanics in detail, verify against
  `app/main.py` and `app/core_store.py` directly rather than this file.
- `uploaded_files.category` (the synchronous lab/document heuristic,
  `_looks_like_lab_result`) and `uploaded_files.ai_doc_type` (the async
  AI classification, one of the 8-value `DOC_TYPES` taxonomy) are two
  **independent** classifications of the same file, for two different
  purposes (immediate record-entry routing vs. a richer display label) —
  worth flagging explicitly in case a reader conflates them, since both
  are "what kind of file is this" answers that can legitimately
  disagree (e.g. `category="lab"` by keyword heuristic while
  `ai_doc_type="clinical_note"` by the richer LLM classifier).
- I did not verify whether `wearable_connections`/`wearable_data_points`
  (present in the vault schema) have any live write/read path reachable
  from `main.py` or the frontend — they weren't in my assigned scope and
  I didn't chase them down; if another domain file references wearables
  as a live feature, double-check it's not dead schema.
