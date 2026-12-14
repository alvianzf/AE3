# Specs changelog

## 2026-12-14 — Unified Hybrid Retrieval (`pgvector` + 1-Shot Neo4j PPR) & `SAME_AS` Synonym Linking

- **Unified Hybrid General Lookup (`app/retrieval/general_lookup.py`, `app/retrieval/seed_search.py`)**:
  - `general_lookup._search_one()` now runs a best-effort 1-shot Neo4j PPR expansion (`ppr.rank_ppr_candidates`) over the top `pgvector`/FTS seed chunks before `clinic-onnx` cross-encoder reranking and RRF fusion, bringing `Entity->Entity` bridges, `SAME_AS` synonyms, and `CITES` provenance into fast General Lookup.
  - `seed_search.seed()` now uses `pgvector_store.search()` and `pgvector_store.search_fulltext()` as primary chunk seeders (falling back to Neo4j only if empty/unavailable).
- **ONNX Entity Synonym Linking (`app/graph/store.py`, `app/main.py`)**:
  - Added `store.link_entity_synonyms()` using `clinic-onnx` `/embed` to create `(:Entity)-[:SAME_AS {score}]->(:Entity)` edges when cosine similarity `>= 0.92`.

## 2026-12-14 — Graph PPR Upgrade (`Entity->Entity` Bridges, Cypher Scoping & Trust Weighting)

- **PPR Subgraph & Calculation Upgrade (`app/graph/store.py`, `app/retrieval/ppr.py`, `app/retrieval/traversal.py`)**:
  - Updated `fetch_ppr_subgraph()` to push `is_private` / `accessible_private_ids`, `folder_path`, and `topic` filters directly into Cypher before `LIMIT`, use directed `COUNT { (e)<-[:MENTIONS]-() }`, and traverse 1-hop typed `(e1:Entity)-[r]-(e2:Entity)` clinical bridges (`type(r) <> 'MENTIONS'`).
  - Updated `rank_ppr_candidates()` to accept `weights` (including `CITES`-inherited weights) and `seed_scores`, weighting PPR output by `0.7 + 0.06 * trust` so higher-trust sources rank ahead of lower-trust neighbors.

## 2026-12-14 — Split Worker Architecture, Go Reference-Link Crawler & Rust ONNX Inference Sidecar

- **Background Reference-Link Crawler (`app/ingestion/link_crawler.py`, `cmd/crawler/main.go`, `clinic-crawler.service`)**:
  - When a KB document is ingested, `extract_reference_urls()` scans for `http(s)://` reference URLs (filtering localhost/private IPs, static assets, and social domains, capped at 15 per document) and enqueues them non-blockingly for depth-1 crawling (`crawl_refs=False` on crawled docs).
  - Implemented `cmd/crawler` in Go (`127.0.0.1:8002`, `MemoryMax=256M`) to stream `.pdf` (up to 25 MB) and HTML→`.txt` (up to 5 MB) directly to disk in temp directories with Playwright fallback for Cloudflare/SPA pages, archiving each crawled document in `originals/` and ingesting it into the KB.
  - Added `(:Document)-[:CITES {url}]->(:Document)` provenance edges (`store.link_citation()`) and `c.cited_by` labels linking every crawled reference back to the citing KB document/expert, plus `store.expand_citation_weights()` so crawled references inherit each practitioner's per-source weight from the citing document.
- **Dedicated Worker Service (`app/worker.py`, `app/main.py`, `clinic-worker.service`)**:
  - Split background ingestion (`ingestion_queue`) and link crawling out of the web process (`clinic.service`, `--workers 1`, `MemoryMax=2G`) into `clinic-worker.service` (`127.0.0.1:8001`, `MemoryMax=3G`) via `CLINIC_WORKER_URL`, plus a 4 GiB `/swapfile` on the VPS.
- **Rust ONNX Inference Sidecar (`rust/onnx-svc/`, `app/retrieval/fusion.py`, `app/clients/local_embedder.py`, `clinic-onnx.service`)**:
  - Built `clinic-onnx` in Rust (`axum` + `ort` + `tokenizers` + `hf-hub`) on `127.0.0.1:8003` (`MemoryMax=512M`) serving `/rerank` (`Xenova/ms-marco-MiniLM-L-6-v2`) and `/embed` (`Xenova/all-MiniLM-L6-v2`).
  - Deferred `torch` / `transformers` imports inside `_load()` and routed `cross_encoder_scores()` and `LocalEmbedderClient.embed()` through `ONNX_SERVICE_URL` so Python web and worker processes avoid loading ~450 MiB of PyTorch per process.

## 2026-12-13 — Multi-Language Default Initial Intake, KB-Only Functional Lab Ranges & PDF Summary/Disclaimer

- **Default Initial Health Questionnaire (EN / NL / FR)**
  (`app/default_questionnaires.py`, `app/core_store.py`, `app/main.py`,
  `web/src/routes/(practitioner)/practitioner/questionnaires/+page.svelte`,
  `web/src/routes/(admin)/admin/questionnaires/+page.svelte`,
  `web/src/routes/intake/[token]/+page.svelte`):
  - Added `language` (`en`, `nl`, `fr`, default `en`) to `questionnaires`,
    `QuestionnaireIn`, and the admin/practitioner questionnaire builders, plus
    localized UI chrome (`EN` / `NL` / `FR`) on `/intake/[token]`.
  - Seeded the 11-section *Initial Health Questionnaire (for Women)* in
    English, Dutch, and French (`ensure_default_initial_questionnaires()`,
    called idempotently at boot in `app/main.py` `lifespan`) as editable
    site defaults (`practitioner_id IS NULL`, `kind='initial'`).
  - Added a **Duplicate & Edit** action in the practitioner questionnaire
    view-only modal so practitioners can clone and customize any language
    default in one click.
- **KB-Only Functional Lab Ranges & Flagged-Only Biomarker View**
  (`app/reasoning/clinical_state.py`, `app/main.py`,
  `web/src/routes/(practitioner)/practitioner/clients/[id]/+page.svelte`):
  - Updated `FUNCTIONAL_FLAG_SYSTEM` in `apply_functional_flags()` so
    biomarker ranges and flags are evaluated **strictly** against Knowledge
    Base functional/optimal ranges; markers without a KB functional range
    are marked `unknown` with an empty `reference_range` instead of falling
    back to conventional lab ranges.
  - Removed the `Show N in-range / unflagged markers` toggle from
    `clients/[id]/+page.svelte` so only flagged biomarkers render in the
    Record view, and filtered the PDF `Flagged Biomarkers Snapshot` to
    flagged markers only.
- **PDF Consultation Summary Table & Medical Disclaimer** (`app/main.py`):
  - Added a top-of-report **Consultation Summary Table** (`Date`, `Client`,
    `Consultation Topic`, `Practitioner`) and a footer medical disclaimer
    (*"Disclaimer: This report is for informational and educational purposes
    only and does not constitute medical advice, diagnosis, or treatment."*)
    to `me_download_document_pdf()`.

## 2026-12-10 — Full Client Data & Lab Report Retrieval in Consult

- **Consult Auto-Routed Document Upload** (`app/main.py`,
  `web/src/routes/(practitioner)/practitioner/consult/+page.svelte`,
  `tests/test_patient_context.py`):
  Added `POST /api/me/consult/upload` (`_classify_consult_upload()` via
  `Role.CHECKER` with lab/client-name fallback) and updated the Consult
  composer attachment button to accept documents (`.pdf`, `.docx`, `.txt`,
  `.md`, `.csv`) alongside images. Uploaded documents are automatically
  classified as either client clinical data (ingested via
  `_save_uploaded_file()` and immediately available in chat) or library
  reference material (staged and promoted into the practitioner's personal
  knowledge library via `_promote_staged_async(..., personal=True)`).
- **Unfiltered Client Context & Lab Reports** (`app/patient/context.py`,
  `tests/test_patient_context.py`):
  Removed the 10-entry cap on `recent_labs`, the 2,500-char cap on
  `questionnaire_summary`, and the top-k vector filtering / character caps
  in `load_relevant_documents()`. Every `extraction_status == "done"`
  uploaded file's full `extracted_text` is now included on every Consult
  turn (preventing lab reports from collapsing to their 400-char
  `record_entries` header when chunking/embedding fails or top-k misses),
  and `get_patient_context()` now also includes `lab_state` from
  `vault.get_clinical_state()`.
- **Mid-Consult Lab Additions & Lab Classification** (`app/main.py`,
  `web/src/routes/(practitioner)/practitioner/consult/+page.svelte`):
  Removed the 2,500-char trim on `initial_summary` in `me_consult` and
  labeled it as a session-start snapshot so live `Client context`
  supersedes it when labs or files are added mid-consultation; expanded
  `_LAB_RESULT_MARKERS` for common lab units/headers (e.g. `10^9/l`,
  `10^12/l`, `ug/l`, `µg/l`, `pmol/l`, `nmol/l`, `test date`, `complete
  blood count`); and refreshed `loadClientRecord(clientId)` when switching
  to the `Client Record` tab in Consult.

## 2026-12-09 — Consult Composer Containment & Collapsible Navigation / Client Sidebars

- **Consult Composer Containment**
  (`web/src/routes/(practitioner)/practitioner/consult/+page.svelte`):
  Fixed the middle `.chat-main` column's `.composer` spilling underneath
  the right-hand `Drafts` / `Client Record` pane at desktop widths where
  `.mode-toggle` + `.scope-picker` exceeded the `1fr` track. Added
  `overflow: hidden` on `.chat-main`, `min-width: 0` + `grid-template-columns:
  minmax(0, 1fr)` on `.composer`, `flex-wrap: wrap` on `.composer-row`
  (keeping `.input-row` `nowrap` with `min-width: 0` / `width: 100%` on
  `textarea`), and `max-width: 12rem; text-overflow: ellipsis` on
  `.scope-picker select`.
- **Collapsible App Rail & Consult Clients Sidebar**
  (`web/src/lib/components/Rail.svelte`,
  `web/src/routes/(practitioner)/practitioner/consult/+page.svelte`):
  Added a collapse toggle (`.rail-collapse-btn`, `localStorage` key
  `fhc_rail_collapsed`) shrinking `.rail` to a `4.25rem` icon-only column,
  and a `.chat-topbar` `Hide clients` / `Clients` toggle
  (`.sidebar-collapse-btn`, `localStorage` key
  `fhc_consult_sidebar_collapsed`) hiding the Consult Clients/History sidebar
  and widening `.chat-shell` to `minmax(0, 1fr) minmax(0, 480px)` for the
  chatbox and Drafts editor.

## 2026-12-07 — Reader `max_tokens` Headroom, `DeepSeek-V4.1-Flash-1017` Reader Swap, and Parallel PDF OCR

- **Reader `max_tokens` & Model Swap** (`app/ingestion/pipeline.py`, VPS `.env`):
  Found live: `zai-org/GLM-5.3-Flash` ignores `NO_THINKING` (`thinking`,
  `chat_template_kwargs`, `reasoning_effort`, `enable_thinking`) and spent all
  `2_000` `max_tokens` on `reasoning_tokens`, returning `content=""`
  (`finish_reason="length"`) and failing `read_source()` with
  `returned no usable JSON (twice)`. Raised `read_source()` `max_tokens` from
  `2_000` to `10_000` (still well below a 40,960 ceiling alongside
  `_reader_sample()`'s ~11K-token cap) and switched VPS `READER_MODEL` to
  `deepseek-ai/DeepSeek-V4.1-Flash-1017` (which respects `NO_THINKING` with
  `reasoning_tokens=0`).
- **Parallel PDF OCR & Shared Nebius Client** (`app/ingestion/ocr.py`,
  `tests/test_hybrid_ocr.py`):
  Extracted `_run_ocr_jobs()` using `ThreadPoolExecutor(max_workers=6)` so
  `ocr_scanned_pdf()` and `ocr_sparse_or_visual_pages()` rasterize pages on
  the main thread and run `ocr_image()` concurrently while preserving page
  order. Added a thread-safe shared Nebius `OpenAI` client
  (`_get_nebius_client()`, `timeout=60.0`) for `nvidia/Nemotron-3.5-Super-VL`
  and `_state_lock` around `_anthropic_exhausted` short-circuiting.

## 2026-12-03 — Hybrid Two-Tier OCR, HippoRAG 2 PPR, Fuzzy Search & Source-Listing Routing, and Multi-Thread Ask the Library

- **Hybrid Two-Tier OCR & Visual Extraction** (`app/ingestion/ocr.py`,
  `app/main.py`):
  Replaced all-or-nothing blank-PDF OCR detection with per-page
  `ocr_sparse_or_visual_pages()` (triggers when a PDF page has `< 100` chars
  of text or `< 400` chars alongside embedded images/diagrams). Added Tier 1
  free local CPU OCR (`rapidocr_onnxruntime` / `pytesseract` when installed)
  for sparse text pages and Tier 2 Vision-Language Model extraction (Anthropic
  Claude Vision or open-weight `Qwen/Qwen2.5-VL-72B-Instruct` via Nebius)
  for handwritten notes and chart/gauge/dial visuals (e.g. DUTCH reports).
- **HippoRAG 2 Personalized PageRank** (`app/retrieval/ppr.py`,
  `app/graph/store.py`, `app/retrieval/traversal.py`):
  Added pure-Python sparse power-iteration PPR (`personalized_pagerank()`,
  `rank_ppr_candidates()`) over degree-bounded (`2 <= deg(e) <= 300`)
  `Chunk <-> Entity <-> Chunk` + `NEXT_CHUNK` subgraphs fetched by
  `fetch_ppr_subgraph()`, integrated into `two_stage_discover()` and
  `GraphTraversalRetriever.retrieve_streaming()` with inverse-degree damping.
- **Fuzzy Search & Source-Listing Query Routing**
  (`app/retrieval/pgvector_store.py`, `app/retrieval/general_lookup.py`,
  `app/retrieval/seed_search.py`, `app/graph/store.py`,
  `app/reasoning/reasoner.py`, `web/src/lib/fuzzy.ts`):
  Added `search_titles()` + `is_source_listing_query()` with multi-token
  ranking and `rerank()` pinning so catalog queries (*"Find all sources from
  Sara Gottfried"*) list every matching source with `[n]` citations rather than
  an author bio; added `_or_prefix_tsquery()` in Postgres FTS, `_fuzzy_lucene_query()`
  (`~1` / `*`, excluding reserved Lucene boolean words) in Neo4j FTS, fuzzy
  fallback in `list_documents()`, and `fuzzyMatch()` across frontend search UIs.
- **Multi-Thread Ask the Library & Settings Breakdown** (`app/core_store.py`,
  `app/main.py`, `app/token_tracker.py`, `web/src/lib/components/AskLibraryModal.svelte`,
  `web/src/routes/(admin)/admin/settings/+page.svelte`):
  Added `thread_id` conversation threads with two-pane modal UI, persisted
  per-model token/USD stats in `core_store`, forwarded `models` in
  `/api/admin/system-usage`, and placed AI Model Provider + Nebius budget in a
  2-column row with `nowrap` fixes across console buttons/pills/tabs.

## 2026-12-02 — Default consult to `general_lookup`, switch Reasoner/Checker routing, fix lab table & report checking, and restore sequential auto-redraft UI

- **Consult default & fast Reasoner/Checker routing** (`app/main.py`,
  `app/config.py`, `app/reasoning/reasoner.py`, `app/clients/llm_client.py`,
  `web/src/lib/consultStream.ts`, `web/src/routes/(practitioner)/practitioner/consult/+page.svelte`,
  `web/src/routes/(admin)/admin/settings/+page.svelte`):
  Defaulted `retrieval_mode` to `general_lookup`, switched `CHECKER_LLM_MODEL`
  to `deepseek-ai/DeepSeek-V4.1-Flash-1017` (3x faster on multi-panel lab
  checks), routed `general_lookup` Reasoner and session document drafting to
  `DeepSeek-V4.1-Flash-1017` with automatic HTTP `529` fallback to
  `DeepSeek-V4-Pro-0813` (cutting a 5.6k-char consult replay from `105.9s` /
  `70.5s` TTFT to `40.6s` / `0.65s` TTFT), and raised `_STREAM_MAX_SECONDS`
  from `90.0` to `150.0` for `deep_research` thinking passes.
- **Lab table & client-report Checker fixes** (`app/reasoning/llm_checker.py`,
  `app/reasoning/reasoner.py`, `app/main.py`):
  Raised `_MAX_PATIENT_CONTEXT_CHARS` (`12_000` → `30_000`), split
  `patient_context_text` by `--- from ` uploaded document boundaries so each
  lab PDF is its own `[E#]` passage, skipped Markdown table separators
  (`_MD_TABLE_SEP`), passed consult `turns` + `patient_history_text` to
  `me_draft_document`'s `llm_checker.check()` call, added
  `strip_empty_headings()` + empty numbered-list cleanup in
  `_strip_unsupported()`, and reinforced inline `[1]`/`[2]` citation
  preservation in `CLIENT_REPORT_SYSTEM`.
- **Sequential auto-redraft & progress indicator**
  (`web/src/routes/(practitioner)/practitioner/consult/+page.svelte`,
  `web/src/lib/components/consult/DocumentPane.svelte`):
  Restored `autoRedraftBothDocuments()` sequentially (`clinician_note` then
  `client_report`) after each answered consult turn and added a spinner +
  progress bar (`isDrafting`) in `DocumentPane`.
- **Report & consult quality + sources fallback** (`app/reasoning/reasoner.py`,
  `app/reasoning/llm_checker.py`, `app/main.py`):
  Upgraded `REASONER_SYSTEM` and `CLIENT_REPORT_SYSTEM` to connect lab
  findings to physiological mechanisms (distinguishing primary deficits from
  compensatory adaptations) and concrete individualized actions, raised
  `_MAX_PATIENT_CONTEXT_CHARS` (`30_000` → `60_000`) so draft verification
  never truncates consult turns, and surfaced top 5 retrieved sources in
  `me_consult` when `traversal.accumulated` is non-empty even if a lab-heavy
  answer omits inline `[1]` brackets.
- Updated `specs/architecture.md`, `specs/retrieval-and-consult.md`, and
  `specs/client-record.md`.

## 2026-12-02 — Retry HTTP 529 on streamed Reasoner calls and switch off overloaded `-fast` endpoint

Found live: `deepseek-ai/DeepSeek-V4.1-Flash-1017-fast` returned HTTP
`529 System is overloaded` on Nebius, which the OpenAI SDK does not
automatically retry. Added a 1-second pre-stream retry in
`LLMClient.chat_text_stream()` (`app/clients/llm_client.py`) for
transient status codes `(429, 500, 502, 503, 504, 529)`, and moved
`REASONER_MODEL` to the standard `deepseek-ai/DeepSeek-V4.1-Flash-1017`
endpoint.

## 2026-12-02 — Fix 3.5–5.8 minute Reasoner stalls, compact Reasoner/Checker context, and add wall-clock stream cap

Live VPS telemetry after the retrieval/pre-filter fixes showed retrieval
down to `2.5s–15.9s`, while `Role.REASONER` (`moonshotai/Kimi-K3`) alone
consumed `212s–345.8s` (81%–88% of total consult time, emitting up to
`14,995` output/thinking tokens at ~43 tok/s) because `OpenAI`'s
`timeout=90.0` only guards idle socket reads, not total stream duration.

- **Switched `REASONER_MODEL` to `deepseek-ai/DeepSeek-V4.1-Flash-1017-fast`**
  (benchmarked live on VPS at `0.93s` total, `0.39s` TTFT with streaming
  `reasoning_content`, vs `212s–345s` on `Kimi-K3`), and added pricing
  for `DeepSeek-V4.1-Flash-1017-fast` and `DeepSeek-V4-Pro-0813` to
  `app/nebius_budget.py`.
- **Added total wall-clock stream deadline (`_STREAM_MAX_SECONDS = 90.0`)
  and capped Reasoner `max_tokens` at `8_192`** (`app/clients/llm_client.py`,
  `app/reasoning/reasoner.py`) so a slow-dripping stream cannot run past
  90s undetected.
- **Compacted Reasoner and Checker context** (`app/main.py`,
  `app/patient/context.py`, `app/reasoning/llm_checker.py`):
  - `patient.context` caps `questionnaire_summary` at 2,500 chars.
  - `me_consult` and `me_library_chat` keep the last 2 turns verbatim,
    compact older turns (`[:-2]`) to 1-line summaries, and trim
    `initial_summary` in `context_prefix` to 2,500 chars.
  - `llm_checker.check()` (`_cited_citations()`) passes only the `[N]`
    citations actually referenced in `reasoned.text` (falling back to all
    citations when no `[N]` markers exist, e.g. Turbo mode) with
    2,000-char chunk / 12,000-char patient-context limits.

Touches `architecture.md` and `retrieval-and-consult.md`.

## 2026-12-02 — Stream document drafting, fixing the silent proxy-timeout hang

Reported live: Practitioner Note / Client Report drafting "doesn't
draft, button does nothing/timed out." Reproduced directly against
production: a single draft call to `Role.REASONER`
(moonshotai/Kimi-K3 on Nebius's shared endpoint) took 60-170s+ across
two separate real runs. Unlike the Consult chat answer, which already
switched to `chat_text_stream` specifically to avoid this failure
mode, `generate_session_document()` still called the plain blocking
`chat_text()` — so the SSE connection sent zero bytes for the entire
span. A connection quiet that long gets killed by the proxy layer
(nginx/Cloudflare) before the backend ever gets a chance to respond
with a clean error, which is exactly what "button does nothing"
looks like from the practitioner's side.

Fix: new `reasoner.generate_session_document_streaming()` (same
prompt, same model call, via `chat_text_stream`), wired into
`app/main.py`'s draft route to forward `answer_delta`/
`reasoning_delta` SSE events the same way the consult route already
does. Verified live afterward: a real draft call streamed 934 delta
chunks over 93.9s total with no silent gap after the first token —
confirming the connection now stays alive throughout instead of going
quiet. The shared prompt-building was extracted into
`_build_document_prompt()` so `_auto_draft_session_documents`'
background path (no SSE connection to stream over, so it keeps using
the original non-streaming `generate_session_document()`) and the
new streaming route build the identical prompt from one place.

## 2026-12-02 — Scope max_retries=0 to chat_json's own call, not the whole client

Found live: a Consult request failed outright with "The AI service is
temporarily unavailable" on the Reasoner's answer step, right after the
same-day fix for `chat_json()`'s retry-stacking bug (SDK `max_retries=2`
silently multiplying its own 2-attempt loop into 6x the per-call
timeout). That fix set `max_retries=0` on the whole `LLMClient`/
`AnthropicLLMClient` constructor — which also disabled the SDK's retry
for `chat_text`/`chat_text_stream`, neither of which has a retry loop of
its own. The Reasoner's one-shot streaming answer depends on the SDK
silently retrying a transient blip; with the client-wide override, a
single flaky connection now failed the whole request instead of
recovering invisibly, the exact failure mode the original fix was
trying to prevent elsewhere.

Fix: `max_retries=0` now lives only on `chat_json()`'s own
`with_options(...)` call (both `app/clients/llm_client.py` and
`app/clients/anthropic_client.py`), not the client constructor —
`chat_text`/`chat_text_stream`/the tool-calling loop keep the SDK's
default retry.

Also found while diagnosing: the three bare `except openai.APIError:`
handlers in `app/main.py` (consult, library chat, document draft
streams) logged nothing at all on a real failure — a production
incident here produced zero grep-able trace, which is why this took
reading the SDK-level change's diff rather than a one-line log search.
Added `logging.warning(...)` to each, with the actual exception.

`tests/test_llm_checker.py`'s `test_llm_clients_disable_sdk_max_retries`
replaced with `test_chat_json_disables_sdk_retry_for_its_own_call_only`
— asserts the override on `chat_json()`'s own call instead of the
client constructor.

## 2026-12-02 — Cross-encoder + RRF pre-filter before the LLM relevance judge

Built from a live benchmark against `recall_eval.py`'s 12 cases on
production (run via a separate tool, Gemini's Antigravity, against this
app's own eval script): a local cross-encoder
(`cross-encoder/ms-marco-MiniLM-L-6-v2`, ~1.3s on this VPS's CPU for
~80 merged candidates) scores every merged vector/fulltext candidate
directly against the question, and reciprocal rank fusion (RRF, `k=60`)
combines the vector/fulltext/cross-encoder rankings into one score to
decide which ~25 (`fusion.PREFILTER_KEEP`) of the merged pool survive —
before the LLM judge (`general_lookup.rerank()` /
`traversal.llm_judge_relevance()`) ever sees them, shrinking that call's
prompt and making it faster without changing what it decides: a
pre-filter only, never the final keep-or-drop call.

New shared module `app/retrieval/fusion.py` (`cross_encoder_scores()`,
`rrf_fuse()`) — same lazy-singleton-model pattern as
`app/clients/local_embedder.py`. Wired into both
`general_lookup.lookup()`'s `_search_one()` and deep_research's seed
stage (`seed_search.seed()`), per the benchmark's own recommendation to
cover both retrieval paths.

Verified live afterward: re-ran `recall_eval.py` against production
with the pre-filter forced off (`PREFILTER_KEEP` monkeypatched to a
huge value) and with it on — identical 11/12 pass rate either way,
confirming the one failing case ("DUTCH Dozen... androgen levels") is a
pre-existing gap (the benchmark's own docstring already allows for a
case needing an update when the library's content changes), not a
regression this change introduced.

Flagged, not fixed: the cross-encoder is a second resident local model
in the app's one gunicorn worker (same ~22M-param size class as
`local_embedder.py`'s embedder fallback, see `DEPLOY.md`'s `MemoryMax`
history) — but unconditional rather than an emergency-only fallback, so
it always loads on first real retrieval call. Small relative to the 6G
headroom, not a repeat of that incident, but noted everywhere that
history is discussed.

Touches `retrieval-and-consult.md`, `architecture.md`, `DEPLOY.md`.

## 2026-12-02 — Fix 2–5 minute Consult stalls: SDK retry multiplier, integer-index judging, 2-step entity-bridged chunk hops, surgical Checker repair, and on-demand document redrafting

Investigated 147s–352s (2.5–5.9 minute) production Consult runs via code
audit + live VPS `session_turns` / Neo4j telemetry and fixed six
compounding bottlenecks across retrieval, synthesis, and background work:

- **Disabled hidden 3× SDK retries (`max_retries=0`) and aligned Anthropic
  fast timeouts** (`app/clients/llm_client.py`, `app/clients/anthropic_client.py`):
  `OpenAI(...)` and `Anthropic(...)` both default to `max_retries=2` (3
  attempts per call), which multiplied `chat_json()`'s own 2-attempt loop
  into `6 × 20.0s = ~123s` per timed-out call — proven on production turn
  `2026-12-02 06:09` where `discover` (`127.01s`) and `traversal`
  (`129.68s`) burned `256.7s` in 12 back-to-back 20s timeouts before
  discarding all judgments anyway. Also ported `_FAST_TIMEOUT_SECONDS =
  20.0` for `Role.ANSWER_ENGINE` onto `AnthropicLLMClient.chat_json()`.
- **Switched `llm_judge_relevance` and `general_lookup.rerank` from UUID
  echoing to 0-based integer index lists (`relevant_indices`,
  `max_tokens=2_048`)** (`app/retrieval/traversal.py`,
  `app/retrieval/general_lookup.py`): asking `Qwen3-30B-Instruct` to echo
  30–40 full `uuid:chunk_index` strings generated ~1,500 output tokens
  (taking 23–31s -> guaranteed >20s timeout) AND caused `29/29` candidates
  to fail ID-matching when UUIDs were mangled (`2026-12-01 17:30`).
  Numbering candidates `[0]..[N-1]` shrinks output to ~15 tokens (<1.5s)
  and makes ID mismatches impossible.
- **Eliminated duplicate Hop-0 re-judging and bridged `Chunk -> Entity ->
  Chunk` directly while skipping mega-hubs** (`app/retrieval/traversal.py`,
  `app/retrieval/seed_search.py`, `app/graph/store.py`): `two_stage_discover`
  now judges the combined unique Stage-1 seed + 1-hop Chunk pool once and
  marks `SeedResult.seeds_judged = True` so `retrieve_streaming()` skips
  its duplicate silent Hop-0 call. `store.fetch_hop_neighbors()` now hops
  directly to unvisited `:Chunk` passages across rare/specific shared
  entities (`2 <= degree <= 300`, skipping 1,400–1,870-edge mega-hubs like
  `inflammation`, `oestrogen`, `stress`, `cortisol`) rather than returning
  bare zero-text `:Entity` nodes, and `seed_search.seed()` runs its three
  Neo4j queries concurrently.
- **Separated multi-turn Reasoner history from retrieval queries and
  deduplicated pre-stream embeddings** (`app/main.py`,
  `app/patient/context.py`, `app/clinical_patterns.py`): `me_consult` was
  embedding `body.question` 3× sequentially and pasting 6 full prior turns
  + the opening briefing onto `question` across every hop (80k–166k input
  tokens per consult). Now embeds `raw_question` once inside `stream()`,
  runs client-doc and clinical-pattern lookups concurrently, passes only a
  compact `recent_turns` snippet to query formation/decomposition for
  pronoun resolution, and backgrounds unsummarized prior-session backfill
  on implicit session start.
- **Replaced full `Kimi-K3` Reasoner retry on `"weak"` Checker verdicts
  with fast surgical repair + switched per-turn auto-redrafting to
  on-demand** (`app/reasoning/reasoner.py`, `app/main.py`,
  `web/src/routes/(practitioner)/practitioner/consult/+page.svelte`,
  `web/src/lib/components/consult/DocumentPane.svelte`): a single weak
  sentence previously re-ran non-streaming `Role.REASONER` (`Kimi-K3` CoT,
  measured at `243.4s` on `2026-12-01 17:38`); `revise_unsupported_fast()`
  now edits/drops only the flagged sentences via `Role.CHECKER`
  (`NO_THINKING`, ~1–3s) before re-checking and stripping. Removed
  `autoRedraftBothDocuments()` firing 2 background `Role.REASONER` streams
  after every chat turn on the single Uvicorn worker in favor of a
  highlighted **Update from chat** button in `DocumentPane`.

Touches `architecture.md`, `retrieval-and-consult.md`, and
`client-record.md`.

## 2026-12-02 — Reset Ask the Library state on logout — was leaking across accounts

Found live: a superadmin logged out and into a different admin account
and still saw the first account's "Ask the Library" history. The
backend was already correctly scoped (`GET /api/me/library-chat`
filters strictly by `session["id"]`) — this was a client-side state
leak, not an authorization bug. `askLibrary.svelte.ts`'s `turns`/
`loadedHistory` are deliberately module-level singleton state (so the
Rail button and dashboard card share one conversation), but
`Rail.svelte`'s logout only does a client-side `goto()`, never a full
page reload, so that state survived into the next account's session.
Added `askLibrary.reset()`, called from `Rail.svelte`'s logout handler
before navigating away. Touches `retrieval-and-consult.md` ("Ask the
Library" section).

## 2026-12-02 — Bound retrieval's LLM calls to a short timeout+retry, degrade instead of crash on failure

Found live: a 2.5-minute Ask-the-Library answer where retrieval was by
far the longest step. Root cause isn't the model (already fast,
~1-3s/call on Qwen3-30B-Instruct) — every `chat_json` call shared one
90s timeout (`_CHAT_TIMEOUT_SECONDS`, `app/clients/llm_client.py`), and
Nebius's shared endpoint has real tail latency (measured 6.6s vs 99s
on an otherwise-identical call earlier the same session). One unlucky
draw in a chain of several sequential retrieval calls (decompose,
form_search_query, rerank, per-hop judging) could single-handedly eat
most of a request. `Role.ANSWER_ENGINE` now gets a 20s timeout with
one fast retry (`_FAST_TIMEOUT_SECONDS`/`_FAST_TIMEOUT_ROLES`) instead
of the full 90s — Reasoner/Checker keep the original budget, they
legitimately need it.

Also closed a real gap found while in here: `general_lookup.rerank()`,
`seed_search.form_search_query()`, and `traversal.llm_judge_relevance()`
all had docstrings promising a graceful degrade on failure, but no
`try/except` actually backed that up — a raised exception (a timeout,
in particular) crashed the whole lookup instead of falling back, the
same failure mode the timeout change above was meant to avoid. Touches
`architecture.md` (NFR latency bullet) and `retrieval-and-consult.md`
(NFR Latency/Graceful-degradation bullets).

## 2026-12-02 — Fix 500 when a filename has a non-latin-1 character (em dash, etc.)

Found live: clicking a citation into a document whose original
filename contained an em dash crashed the whole response —
`Content-Disposition`'s `filename="..."` was built from the raw name
with only a non-printable/quote filter, but HTTP headers are
latin-1-encoded, so anything outside that range (`UnicodeEncodeError`)
took the request down before any bytes went out. Three download
routes had the identical bug — `GET /api/sources/{id}/original`,
`GET /api/staged/{id}/file`, `GET /api/me/clients/{client_id}/files/
{file_id}` — factored into one `_content_disposition()` helper in
`app/main.py`: an ASCII-only `filename=` fallback plus
`filename*=UTF-8''...` (RFC 6266) for the real name. Touches
`api-specs.md` (Technical Specs).

## 2026-12-02 — Make citations unobtrusive and actually clickable to the source

Two real problems: citation chips showed the source's truncated title
inline mid-sentence (disruptive to read), and clicking one only
scrolled to a sources accordion that sat collapsed by default — so in
practice it looked like nothing happened. Citations now render as a
plain footnote-style number (full title on hover, via `title=`) and
clicking a chunk-kind citation opens the actual source passage
directly (`openInLibrary()`), the same action the accordion's own
"open in library" button already did; an entity-kind citation (no
single source document) still falls back to expanding the accordion
and scrolling. Ask the Library's modal had no click handler on
citations at all; it gets the same fix. Touches
`retrieval-and-consult.md` (Citation rendering section).

## 2026-12-02 — Move Answer Engine and Checker off GLM-5.3-Flash/Kimi-K3 — hidden thinking can't be disabled

Found live: GLM-5.3-Flash and Kimi-K3 both run hidden chain-of-thought
by default, and no `extra_body` shape tried (`thinking.disabled`,
`chat_template_kwargs.enable_thinking`, top-level `enable_thinking`)
stops it on this Nebius account — `general_lookup`'s full pipeline
cost 80s for what should be a handful of fast, structured calls.
Moved `RETRIEVAL_MODEL` (`Role.ANSWER_ENGINE`: search-query formation,
rerank, hop judging) and `CHECKER_LLM_MODEL` back to
`Qwen/Qwen3-30B-A3B-Instruct-2507` — confirmed zero hidden reasoning,
~0.2-0.3s/call. Reasoner stays on Kimi-K3 (the one call where thinking
is a deliberate tradeoff, now streamed live rather than silent — see
the 2026-12-01 "Cap Reasoner max_tokens" entry below). Production
`.env` change only, no code deploy for the swap itself; this commit
just corrects `app/nebius_budget.py`'s pricing-table comment about
which model serves which role. Touches `retrieval-and-consult.md`.

## 2026-12-01 — Shrink the portal's border-radius tokens — content was clipping at the corners

The portal redesign bumped `--r-lg` to 22px (landing-page scale) to
read as the same product as the public site, but on cards/panels
actually holding content that's too round — inner elements visibly
clipped at the corners. Settled at 16px (`--r-lg`, `--tile-r`,
`--table-r`) and 20px (`--sheet-radius`), softer than the old flat
10/16px system but short of the landing page's full curve. Touches
`practitioner-portal-ui.md` (`.portal` token system).

## 2026-12-01 — Show real source titles during a hop, not just a count

A traversal hop's relevance-judging call is a real 60-100s+ round trip
with nothing to show for it beyond "hop 3/5" and a count. `GraphTraversalRetriever.
retrieve_streaming()` (`app/retrieval/traversal.py`) now yields a new
`hop_start` event (`checking_labels`) right before that call starts,
and the existing `hop` event gained `kept_labels` — reported which
sources are being checked and which were kept, by title, surfaced in
the consult/Ask-the-Library UI during "Searching..." instead of just a
count. Same transparency goal as the reasoning-stream entry below,
applied to retrieval instead of generation. Touches
`retrieval-and-consult.md`.

## 2026-12-01 — Cap Reasoner max_tokens and stream its chain-of-thought live

Found live: production's `REASONER_MODEL` (`moonshotai/Kimi-K3`) has
implicit chain-of-thought that cost 30-120s+ per call with the stream
silent the whole time, and `reasoner.py`'s uncapped `max_tokens=100_000`
meant nothing bounded how long that thinking could run. Capped to
20,000 and plumbed a new `("thinking", text)` stream event through
`app/clients/llm_client.py` and `app/clients/anthropic_client.py`, out
through `app/main.py`'s consult/library-chat SSE routes as a new
`reasoning_delta` event, rendered as a dashed "Thinking (unverified,
not the final answer)" panel — never persisted, never
checker-verified, labeled as such everywhere it appears (consult
page and Ask the Library). Touches `retrieval-and-consult.md` (The
Reasoner section).

## 2026-11-30 — Specs restructure: added api-specs.md, domain files now require NFR/data-model sections

Per explicit user request: domain files were product/architecture
prose only — no structured functional/non-functional requirements, no
explicit data-model sections, and no single place describing the HTTP
interface itself (routes were described piecemeal, inline, wherever a
domain file happened to mention one). `specs/README.md` now requires
every domain file to cover Overview/Technical Specs/Functional
Requirements/Non-Functional Requirements/Data Model, and adds
`api-specs.md` as a new, structurally different domain file — organized
around the interface rather than a product area.

Added **`api-specs.md`**: every HTTP endpoint across the app (154
total — 146 registered directly in `app/main.py`, plus 5 in
`app/auth.py`'s `register()` and 3 in `app/billing.py`'s, both easy to
miss with a naive `app/main.py`-only route grep since they're
registered from a separate module). Organized into 10 sections by
portal/domain (Auth & Sessions, Billing, Admin — Library, Admin —
Practitioners/Clients/Questionnaires/Superadmin, Public Site,
Practitioner — Profile/Contacts/Knowledge, Practitioner — Clients/
Consult/Sessions/Record, Questionnaires & Intake Links, Client/Intake
no-login, Infrastructure), each a table of method/path/auth/request/
response/errors. Other domain files should link here for a route's
wire shape instead of re-describing it inline going forward.

All 10 pre-existing domain files retrofitted with the new required
sections (Technical Specs/Functional Requirements/Non-Functional
Requirements/Data Model), existing Overview-style prose left untouched
in every one: `architecture.md`, `auth-and-accounts.md`,
`admin-portal.md`, `ingestion.md`, `knowledge-library.md`,
`retrieval-and-consult.md`, `client-record.md`, `intake.md`,
`practitioner-portal-ui.md`, `public-site.md`. Data Model sections
pull real column/property names directly from `app/core_store.py`,
`app/vault.py`, and `app/graph/schema.py`'s actual `CREATE TABLE`/
`CREATE CONSTRAINT` statements — not paraphrased from naming. Two
UI-only domains (`practitioner-portal-ui.md`) say so explicitly rather
than omitting Data Model silently, per the template's own instruction.
Every file links to `api-specs.md` for a route's wire shape instead of
restating it inline.

Done as nine parallel forked sub-agents (one took architecture.md +
auth-and-accounts.md, one admin-portal.md + knowledge-library.md, one
ingestion.md, one client-record.md, one intake.md + practitioner-
portal-ui.md, one public-site.md; retrieval-and-consult.md was done
directly by the coordinating session, which already had the deepest
context on it from this session's other work), each touching only its
own file(s) to avoid conflicts, then reviewed and committed together
in one pass.

A few real findings surfaced while writing these sections (fixed
inline since each was trivial and directly adjacent to what was being
written, not a separate cleanup pass):
- `public-site.md`'s own "flag for the assembly pass" claiming
  `POST /api/practitioners` was missing/broken was stale — the route
  exists now (`app/main.py`, its own docstring confirms it was fixed
  after being found broken). Updated to describe current reality.

Real gaps surfaced and left as open findings for later, not fixed here
(outside this restructure's scope — flagging, not silently dropping):
- No rate-limiting middleware exists anywhere in `app/main.py` for
  public write endpoints (signup, both contact forms) or for intake
  token guessing (the latter likely moot in practice — 256-bit tokens
  — but worth knowing).
- `contact_practitioner` doesn't validate its `email` field at all,
  unlike `site_contact`, which does.
- `ingestion.md`'s own existing "Uncertain" section already flagged an
  unverified `/api/scrape` path; `api-specs.md` lists it under Admin
  Library but `ingestion.md` doesn't describe it in Technical
  Specs/Functional Requirements — worth a dedicated look later, not
  traced in this pass.

## 2026-11-30 — Query decomposition for compound questions (built without a measured gap, on request)

The second of two speculative RAG features explicitly requested despite
no demonstrated gap (`recall_eval.py`'s 12 cases are all single-topic
and already passing). `general_lookup.decompose_query()` — one more
`Role.ANSWER_ENGINE` call judging whether a question is actually
compound, splitting it into 1-3 standalone sub-queries when it is.
Refactored `lookup()`'s pre-decomposition body into `_search_one()` so
each sub-query runs the exact same form-query + dual-embed +
three-way-search pipeline independently, concurrently across
sub-queries, merged/deduped before the existing rerank/cap logic —
unchanged.

Cost: the atomic-question case (the common one) only pays for the one
decompose call, no extra search fanout — `decompose_query()` returns
`[question]` unsplit for those. A genuinely compound question pays
`N×` the search cost, bounded at 3. Falls back to `[question]` on any
failure (same degrade-gracefully pattern as `rerank()`/
`generate_chunk_context()`).

`tests/test_general_lookup.py`: 6 new tests (`DecomposeQueryTests`,
`LookupDecompositionTests`), all 7 existing `lookup()`-calling tests
updated to mock `decompose_query` (one sub-query, unsplit — their own
assertions are otherwise unchanged). 16/16 in this file, 117/117 full
suite. Live verification blocked by the same Anthropic billing outage
as everything else this session that needs a real chat call.

## 2026-11-30 — Full LLM-written contextual chunk summaries (built without a measured gap, on request)

The first of two speculative RAG features explicitly requested despite
no demonstrated recall gap — flagged as "no evidence this is needed,
would cost real money to build and run" before being told to build it
anyway. `app/ingestion/pipeline.py`'s `generate_chunk_context()`: one
`Role.GRAPH_BUILDER` call per chunk writing a real anchor sentence
(what Anthropic's own "Contextual Retrieval" writeup actually does),
replacing the filename-stem-only version `chunk_embedding_text()`'s own
docstring had explicitly deferred for cost. `chunk_embedding_text()`
now takes an optional `context` param — uses the real blurb when
non-empty, falls back to the filename stem otherwise (empty blurb from
a failed generation call, or a caller that never asked for one).

Wired into `ingest()`'s main library path and `scripts/
reingest_library.py` (concurrent per-chunk, `ThreadPoolExecutor(
max_workers=8)`, same pattern as the existing per-passage graph
extraction) — deliberately NOT wired into the two per-client vault
document-upload paths in `main.py`, which stay filename-only
(interactive, latency-sensitive, one client's own files, not the
shared library).

Doesn't retroactively improve the library just ingested this session —
only affects a chunk's embedding at the moment it's computed. Running
it against the existing ~16K-chunk library would mean a *third* full
re-ingest pass this session, each chunk costing one more LLM call;
not run yet — flagging that as a real cost/time decision before doing
it, same as the first re-ingest was explicitly confirmed rather than
run unprompted.

`tests/test_boilerplate_stripping.py`: 4 new tests (2 for
`chunk_embedding_text()`'s context-vs-filename-fallback behavior, 2 for
`generate_chunk_context()`'s own success/failure paths). 111/111 full
suite at the time. Live verification blocked by the same Anthropic
billing outage as everything else this session that needs a real chat
call (Role.GRAPH_BUILDER included — the provider toggle currently
routes every chat role through Anthropic, not just Role.ANSWER_ENGINE).

## 2026-11-30 — deep_research's real bottleneck: an unindexed full graph scan on every hop

The biggest finding of this session's speed/accuracy audit. Profiled
`store.fetch_hop_neighbors()`'s Cypher directly on production
(`PROFILE ...`): `MATCH (n {id: fid})-[r]-(neighbor)` has no label on
`n`, so Neo4j's planner can't use the existing per-label `UNIQUE`
constraint/index on `.id` (Chunk, Entity, and Document each have one)
— it fell back to `AllNodesScan`, scanning the entire graph (388,115
db hits) *per frontier id*, every single hop.

Fixed by labeling the pattern: `MATCH (n:Chunk|Entity {id: fid})` — the
only two labels a frontier id is ever drawn from. The planner now uses
`NodeUniqueIndexSeek`: 15 db hits for the identical query, identical
row counts confirmed before/after. Measured live: per-hop latency went
from ~200ms-1.1s (warm) to ~4-7ms — 30-200x. This dwarfs every other
latency finding in this audit combined (pgvector's ~40ms, the general_
lookup parallelization's ~80ms saved) — this was deep_research's real
cost center, not the LLM judgment calls it was easy to assume were the
bottleneck. Unlike the pgvector case, there's no "library's small
enough today" excuse here either: an unlabeled match scans the whole
graph regardless of corpus size, and only gets worse as the library
grows — this wasn't a thing to defer, it was already costing real time
today.

No test coverage change: `tests/test_traversal.py` mocks
`fetch_hop_neighbors` entirely (never exercises the real Cypher), and
there's no local store/graph integration test file to update. Verified
directly against production's real Neo4j instead — `PROFILE` for the
query-plan change, then direct timing for the latency numbers. Full
local suite: 107/107 (unaffected, since it's all mocked at this
boundary).

## 2026-11-30 — general_lookup speed: parallel searches, provably-safe rerank skip

Two free latency wins identified from the speed/accuracy audit below,
both pure control-flow with no accuracy tradeoff:

1. **Parallelized the three independent searches** (two vector, one
   fulltext) in `general_lookup.lookup()` — they had no data dependency
   on each other but ran sequentially, costing ~3x one search's own
   latency for no reason. Now run concurrently via
   `ThreadPoolExecutor(max_workers=3)`, same pattern ingestion's graph
   extraction already uses.
2. **Skip `rerank()` entirely when the merged pool has <=1 candidate.**
   Considered (and rejected) a broader "skip for small pools" version
   first — that would undermine the reranker's own purpose, since a
   vague question returning few low-quality matches is exactly where a
   bad match matters most. The <=1 case is different: `lookup()`'s own
   fallback-if-empty rule already means a single candidate's verdict
   can never change the outcome either way, so skipping the LLM call
   there is a provably safe no-op, not a tradeoff.

`tests/test_general_lookup.py`: 10/10 pass, unchanged (both changes are
behavior-preserving). Full local suite: 107/107.

## 2026-11-30 — Speed/accuracy audit: vector search still fast, no ANN index needed

`pgvector_store.search()`'s own comment says it uses no ivfflat/hnsw
index — "the library is small enough today... not added preemptively"
— and flags growth as the thing to watch for. After this session's
full-library re-ingest, checked directly: `chunk_embeddings` is now at
15,989 rows (up from whatever it was pre-re-ingest — some single
documents produced 2,000+ chunks each). Measured a real cosine-distance
sequential scan against production at that row count: ~300ms cold,
~40-45ms warm across repeated trials. Still fast enough that an ANN
index isn't warranted yet — noted here so the next person checking this
doesn't have to re-derive it from scratch, and so there's a real number
("~16K rows, ~40ms") to compare against the next time this gets
re-checked, not just the original comment's now-stale "small enough
today."

## 2026-11-30 — Seed-stage relevance judging for deep_research (sixth follow-up)

Found while checking whether deep_research had the same gap the prior
entry fixed in `general_lookup`: it did, and more exposed. `GraphTraversalRetriever.
retrieve_streaming()` put the initial seed chunks/entities (from
`seed_search.seed()`/`two_stage_discover()` — the same vector+keyword
surface-similarity search) straight into `accumulated` and the hop
frontier with zero relevance judgment — only candidates discovered via
*later* hop-expansion ever got judged. A bad seed doesn't just pollute
the answer, it anchors every hop that follows, burning hops exploring
from an irrelevant starting point.

Fixed by reusing the existing `judge_fn`/`llm_judge_relevance` machinery
— no new reranker needed, since it already judges a mix of chunks and
entities. Seeds are now judged exactly like a hop-0 candidate set before
the main loop starts; a seed judged irrelevant is dropped from both
`accumulated` and the frontier (so hop expansion never explores from it)
unless that would leave zero seeds, in which case the unfiltered seed
set is kept (same single-shot-with-no-recovery-hop reasoning as
`general_lookup.rerank()`'s own fallback). Logged into `path_log` at
`hop=0` for the same traceability every later hop's judgment already
gets.

New/updated tests in `tests/test_traversal.py` (2 new, 2 updated for the
now-larger path_log and the now-judged-not-unjudged seed). Full local
suite: 107/107. Live verification still blocked on the same billing
issue as the prior entry.

## 2026-11-30 — general_lookup reranking (fifth follow-up)

Added a reranking step to `general_lookup.lookup()`: `score` (cosine
similarity) and fulltext rank both measure surface similarity, not
whether a passage actually answers the question for this patient — a
passage can share vocabulary with the question while being about
something else entirely.

- New `general_lookup.rerank()` — one batched `Role.ANSWER_ENGINE`
  `chat_json` call judging every merged candidate's relevance at once,
  the same pattern `traversal.py`'s `llm_judge_relevance()` already
  uses for deep_research's per-hop pruning (reused the role rather than
  minting a new one — no new config/provider plumbing needed). Runs
  before the per-document cap, so a document's cap-worth of slots goes
  to passages actually judged relevant.
- Falls back to the unfiltered candidate pool if reranking would drop
  every candidate — a single-shot call with no recovery hop, unlike
  deep_research's iterative pruning across hops.
- New `tests/test_general_lookup.py::RerankTests` (4 cases); every
  existing general_lookup test now stubs `rerank()` as a passthrough so
  tests not about reranking aren't coupled to its internals.

Live verification blocked: production's Anthropic account is out of
API credits (hit while verifying the prior entry's re-ingest) — this
landed on local test coverage alone; live confirmation is pending
billing being restored.

## 2026-11-30 — In-place library re-ingest (fourth follow-up)

The two fixes below (boilerplate-stripped chunking, contextual chunk
embeddings) only benefit documents ingested after they landed — the
existing ~89-document library needed a deliberate re-ingest to actually
pick them up. Investigated the existing "replace a document" upload
path first (`_ingest_pages` with `replaces=` → `store.
ingest_document()`) and found it unsuitable for a bulk pass: it always
mints a brand-new `document_id`, which would orphan every past
consult/library-chat citation of the old id across the library's whole
history, and it has its own pre-existing bug (never cleans up the old
id's `chunk_embeddings` rows on replace, silently duplicating content
in future `general_lookup` searches).

- New `store.rechunk_document(document_id, passages,
  entities_per_passage, relationships)` — replaces a document's Chunk
  subgraph (text, embeddings, entity MENTIONS edges) in place, same
  `document_id`, title, grade, folder, privacy and owner untouched.
  Entities are MERGEd, never deleted (shared across documents).
- New `scripts/reingest_library.py` — for every existing document,
  reads its archived original file, re-extracts pages, strips
  boilerplate, re-chunks, re-embeds with the new contextual filename
  anchor, re-runs per-passage knowledge-graph extraction (needed so
  deep_research's graph traversal doesn't lose every entity for a
  rechunked document), and calls `rechunk_document()` +
  re-mirrors into `chunk_embeddings`. A document with no archived
  original is skipped and reported, not guessed at. Safe to re-run or
  interrupt.

See specs/ingestion.md's chunking section for the full writeup.

## 2026-11-30 — Contextual chunk embeddings + recall regression eval (third follow-up)

Closed out the remaining two items from the research pass below:

- **Contextual chunk embeddings.** New `ingestion_pipeline.
  chunk_embedding_text(filename, chunk_text)` prepends the source's
  cleaned filename to what's handed to `Role.EMBEDDER` — never to what's
  stored as the chunk's `text` (display/citation stays untouched). Found
  live: a chunk embedded alone has no idea what document it's from —
  "the levels were within normal range" is nearly unfindable for a query
  naming the actual test if the chunk itself never repeats that term.
  Zero-cost version of Anthropic's own published "Contextual Retrieval"
  technique (a full LLM-written per-chunk context blurb would anchor
  better still, but costs one more LLM call per chunk across the whole
  library — not done). Wired into both chunking pipelines
  (`ingestion/pipeline.py`'s `ingest()`, `main.py`'s `_run_ingest()`)
  plus per-client vault document and questionnaire-response embedding.
  Only affects a chunk's embedding at the moment it's computed — an
  already-ingested document needs re-ingesting to benefit; nothing
  recomputes an embedding after the fact, so this pass's fix only helps
  future ingests until/unless the existing library is deliberately
  re-ingested (a real cost/time decision, left to the user — not done
  automatically here).
- **Recall regression eval.** New `scripts/recall_eval.py` — a durable
  set of 12 (question, expected real document) pairs, grounded in
  titles from the live library's own catalogue, run against
  `general_lookup.lookup()`. 12/12 passed against production the day
  this was written, confirming this pass's fixes (and the prior two RAG
  follow-ups) work together, not just individually. See
  specs/retrieval-and-consult.md's general_lookup section for how to run
  it.

## 2026-11-30 — RAG accuracy/recall/reasoning research pass (second follow-up)

Researched further ways to make RAG answers more accurate, reason rather
than recite, and not miss library content. Found and fixed, all in
`general_lookup.lookup()`/`pgvector_store.py` and the Reasoner-tier
call sites:

- **Cap-ordering bug, introduced by this same day's earlier per-document
  cap.** It capped *after* sorting by grade, which drops a document's
  least-trusted chunks, not its least-relevant ones — those aren't the
  same thing, since grade is a static per-document trust score with no
  idea which chunk actually answers the live question. Fixed to cap on
  the original relevance order instead (matching `seed_search.seed()`'s
  own per-document cap, which already had this right), sorting by grade
  only for presentation, after the cap.
- **No fulltext/keyword search in general_lookup.** It was pure
  embedding similarity even after the earlier dual-embedding fix — an
  exact term an embedding doesn't lock onto precisely (a drug name, a
  lab code, an acronym) could be missed entirely. New
  `pgvector_store.search_fulltext()` (Postgres `ts_rank` against a new
  generated+GIN-indexed `text_fts` column) runs alongside the two vector
  searches, merged the same way — general_lookup's version of the
  vector+fulltext hybrid `seed_search.seed()` already does for
  deep_research.
- **Relevance score discarded before it reached the Reasoner.**
  `pgvector_store.search()` always computed a cosine-similarity `score`
  per row; `general_lookup` dropped it before building its final
  records. Now carried through onto each citation, so a future
  reranking pass doesn't need a second round-trip to Postgres.
- **Extended thinking disabled for every Role.REASONER free-text call**
  (`reasoner.answer()`/`answer_streaming()`/`library_answer_streaming()`/
  `generate_session_document()`, `turbo.draft_answer_streaming()`) — a
  Kimi-K3-era cost decision (2026-09-14) that, on today's "anthropic"
  provider, was a no-op for the actual live traffic (Role.REASONER
  already ignores it and gets Opus 5/Sonnet 5's adaptive thinking
  regardless) but permanently blocked a thinking-capable Nebius
  `REASONER_MODEL` from ever reasoning, with no way back on short of a
  code change at every call site. Removed from all five call sites;
  `Role.CHECKER` calls and every structured-output (`chat_json`) call
  keep it, unaffected, since those are format-bound, not the answer
  itself, and (on Anthropic) forced tool-use is structurally
  incompatible with extended thinking anyway.

Not done (flagged, not pursued this pass): contextual chunk embeddings
(prepending a document-context header before embedding, Anthropic's own
published "Contextual Retrieval" technique) — the highest-leverage
remaining recall fix, but requires re-embedding/re-ingesting the whole
library to benefit existing documents, a bigger cost/time decision than
this pass's fixes; and a persistent recall regression eval set, so a
future change can't silently reintroduce a recall gap with nothing
catching it. See specs/retrieval-and-consult.md's general_lookup and
Reasoner sections.

## 2026-11-30 — Retrieval depth/breadth + chunk quality + anti-hedging (RAG follow-up)

Same benchmark that surfaced the Checker meta-commentary issue below also
surfaced three more weaknesses, all addressed in this pass:

- **Reasoner over-hedging.** The live answer opened with "Nothing in this
  library directly states a typical cause..." before a real, substantive,
  well-cited answer — the existing one-sentence-total-refusal rule
  misapplied as an opening disclaimer. Both `REASONER_SYSTEM` and
  `LIBRARY_CHAT_SYSTEM` now explicitly forbid leading with absence: that
  refusal is only for when there's genuinely nothing to reason from; any
  answer with real substance leads with its strongest supported
  conclusion, caveats after. `LIBRARY_CHAT_SYSTEM` also never got the
  "reasonable clinical inference" loosening `REASONER_SYSTEM` already had
  (specs/v16/01) — it still forbade inference outright, a stricter
  standard than consult for the same retrieval. Fixed to match.
  See specs/retrieval-and-consult.md's Reasoner / "Ask the Library"
  sections.
- **Chunk quality for slide-deck sources.** Retrieved chunks from a
  slide-deck PDF were full of a copyright line repeated once per slide,
  diluting real content within each chunk's size budget. New
  `ingestion_pipeline.strip_repeated_boilerplate()` drops any line
  recurring verbatim across a third or more of a multi-page source's
  pages, before chunking — a no-op for book-style sources. Wired into
  every multi-page chunking call site. See specs/ingestion.md. Note:
  this only affects future ingests — already-ingested library documents
  would need re-ingestion to benefit, a separate decision given the
  cost/time of re-uploading existing sources.
- **Retrieval depth/breadth.** `general_lookup.lookup()` had no
  per-document cap on its merged results, unlike `deep_research` — a
  real benchmark run returned 5 of 15 chunks from one document. Now
  capped at `cfg.traversal_max_chunks_per_document_final` per document,
  applied after the existing trust-sort so each document's highest-trust
  chunks survive. See specs/retrieval-and-consult.md's general_lookup
  section.

## 2026-11-30 — Checker: stop flagging meta-commentary as "unsupported"

Found live while benchmarking the app's live RAG answer against plain Claude
on the same functional-medicine question (same prompt, one with retrieval,
one without): the Checker flagged 5 of 15 sentences "unsupported," but none
of the 5 were clinical claims — they were the Reasoner describing the
evidence itself ("nothing in this library states X," "these sources agree
on every point," "the library doesn't contain dosing details"). Those are
true by construction whenever the writer actually looked at the evidence
given; they can't be a hallucinated clinical claim, so bundling them into
the same "unsupported" bucket as an actual invented fact made every honest
hedge about sparse library coverage look like a fabrication.

Fixed in `app/reasoning/llm_checker.py`: `CHECK_SCHEMA`/`CHECK_SYSTEM` now
ask for a `meta_commentary` boolean per sentence alongside the existing
`supporting_evidence_indices`; `check()`'s grounding logic treats
`meta_commentary: true` as supported regardless of evidence indices. A
response that omits the field defaults to non-meta (fails closed, same as
before). Touches `specs/retrieval-and-consult.md`. New test file
`tests/test_llm_checker.py` (3 cases): a meta sentence passes with no
evidence; a real clinical claim with no evidence still fails; a response
missing the new field still fails closed.

## 2026-11-30 — retrieval: search two angles (formed query + raw question), not one

Reported by the user: real answers were coming back bad or incomplete even
when the source material genuinely existed in the library — "sometimes you
don't infer, think, or reason enough." Traced to every retrieval path being
single-shot: one LLM call forms one paraphrase of the question, one
embedding gets searched once, and whatever comes back is final — no retry,
no second phrasing, no broadening if that one paraphrase happened to drift
from how the source material is actually worded. `general_lookup.lookup()`
makes this worse because `pgvector_store.search()` has no similarity floor
— a bad query doesn't fail loudly, it just quietly returns irrelevant
chunks that get handed to the Reasoner as "the context."

Fixed in `app/retrieval/seed_search.py`'s `seed()` (used by deep_research's
`two_stage_discover()`) and `app/retrieval/general_lookup.py`'s `lookup()`:
both now embed the LLM-formed `search_query` **and** the practitioner's raw
question text in one batched `Role.EMBEDDER.embed()` call, search both
embeddings, and merge the hit sets (dedup by chunk id) — a second angle of
search before concluding nothing exists, the way a careful search would
retry with different wording rather than trust one phrasing. No new LLM
reasoning call; just one extra string in an already-batched embed call and
one extra cheap vector query per path. Touches `specs/retrieval-and-consult.md`.
Tests: `tests/test_general_lookup.py` gained a merge/dedup case; both
existing cases updated for the now-batched two-embedding call.

## 2026-11-30 — specs reorganized: v1–v16 version folders → flat domain files

`specs/` was 16 version folders (`v1/` through `v16/`, plus a `v4.1`/`v4.2`/
`v6.1`–`v6.20` sub-sequence), each a dated snapshot — over 100 numbered docs
total, describing the system at many different points in its history, several
long since superseded by later ones. Consolidated into one flat `specs/`
folder with a file per domain (`architecture.md`, `auth-and-accounts.md`,
`admin-portal.md`, `ingestion.md`, `knowledge-library.md`,
`retrieval-and-consult.md`, `client-record.md`, `intake.md`,
`practitioner-portal-ui.md`, `public-site.md`), each describing the CURRENT
state of that domain only — written fresh against the actual codebase, not
transcribed from the old docs (old specs were used as a completeness
checklist, code was the tiebreaker wherever they disagreed). All 16 version
folders deleted (full history remains in git). `specs/README.md` rewritten
to state the new rule going forward: a real change edits the relevant domain
file in place AND adds a dated entry here — never a new version folder, never
duplicate content living in two places.

`specs/known-superadmin-gaps.md` and `specs/known-user-gaps.md` moved to a
new top-level `docs/` folder (entirely superseded/historical at this point —
every superadmin gap confirmed fixed in current code, and `known-user-gaps.md`
is entirely about the `(client)` portal, which no longer exists). `docs/` is
also where `journey-audit-pass-a.md`, `journey-audit-pass-b.md`,
`user-journey-audit.md`, `ux-implementation-spec.md`, `ux-research-findings.md`,
`Practitioner-Portal-Manual.pdf`, `FHC-HOMEPAGE-SPEC.md`, and `PLAN.md` (all
previously loose at the repo root) now live — research notes, audits, and
reference manuals, as distinct from `specs/`'s "how the system is built."

Found and fixed incidentally while writing `public-site.md`: **public
practitioner signup (`POST /api/practitioners`) never existed at all** —
`web/src/routes/(public)/join/+page.svelte` has always POSTed there, and
`admin_create_practitioner`'s own docstring referred to it as if it did, but
only `GET`/`QUERY` were ever defined. Confirmed live on production: every
real signup attempt was returning 405. Fixed, tested, and verified live
(creates a pending/basic practitioner, as a self-signup should, distinct
from the admin-create route's immediate approval).

## 2026-11-30 — Reasoner loosened to match the Checker's own inference standard

Resolves the "open decision" flagged the same day in the retrieval-recall
investigation below: confirmed with the user, `REASONER_SYSTEM`
(`app/reasoning/reasoner.py`) now explicitly allows "a reasonable clinical
inference drawn directly from facts the evidence actually states" — the
same standard `llm_checker.py`'s `CHECK_SYSTEM` already judged answers by.
Previously the Reasoner refused to answer in cases its own Checker would
have accepted as grounded. Inventing a fact no passage gives is still
forbidden; the Checker still re-verifies every answer afterward either
way — this aligns the two standards, it doesn't remove the safety net.
See [retrieval-and-consult.md](retrieval-and-consult.md).

## 2026-11-30 — v16, retrieval recall investigation & Ask the Library prompt fix

Dedicated investigation into a
recurring practitioner complaint ("the library has it but Consult says
no"), confirmed and fixed two real bugs, flagged one open decision:
- **CLI ingestion never mirrored into pgvector** (see [ingestion.md](ingestion.md)): `app/ingestion/pipeline.py`'s `ingest()` wrote to Neo4j but never called `pgvector_store.save_chunk_embeddings()`, so any document ingested via the CLI (`app/cli.py`'s `cmd_ingest`) was permanently invisible to General Lookup. Confirmed locally (11/12 dev documents missing); checked against production and found clean (production's library was built entirely through the web-upload path) — fixed regardless, since the bug is real wherever the CLI path is used.
- **Orphaned pgvector rows after document deletion**: found live while checking the above against production — 2 documents deleted from the admin library still had full pgvector rows, meaning General Lookup could still surface and cite a document that no longer existed. Cleaned up directly in production after confirming neither document still existed in Neo4j.
- **Reasoner-vs-Checker refusal asymmetry (open decision, not changed)**: `REASONER_SYSTEM` forbids any clinical inference not directly and specifically stated; `llm_checker.py`'s `CHECK_SYSTEM` explicitly allows "a reasonable clinical inference drawn directly from facts the evidence actually states" when judging that same answer afterward. The generation-time bar is measurably stricter than the system's own verification-time bar — likely the dominant remaining cause of the complaint, flagged for a product decision rather than changed unilaterally.
- **Turbo mode's title list hard-filtered by grade** (minor, fixed): `list_accessible_titles()` called `store.catalogue(min_grade)`, which excludes rather than just sorts — inconsistent with every other retrieval path. Now calls `store.catalogue(1)`.
- **Ask the Library's answer prompt** reused the consult `REASONER_SYSTEM` wholesale, producing "## Confirm with client" / "## Next steps" structure in a flow with no client. New `reasoner.LIBRARY_CHAT_SYSTEM` + `library_answer_streaming()` drops the consultation template for a plain grounded-answer prompt, and stopped feeding the neutral placeholder patient's "none recorded" boilerplate to the Checker as if it were real evidence.

## 2026-11-05 — v15, library studio & tags window, multi-file uploads, graph overhaul, responsive mobile shell & consult AI briefing

See [v15/README.md](v15/README.md). Shipped comprehensive v15 feature suite and architectural reconciliation ([v15/11](v15/11-v15-system-drift-and-architecture-reconciliation.md)):
- **Library Studio & Dual-Window Organization**: macOS Finder-inspired studio window chrome (`.finder-toolbar`, dynamic collapsible `.inspector`, `.pathbar`). Introduced dedicated **Tags & Categories** organization window (`mainTab = 'tags'`) alongside `Folders` and `Graph` on the exact same dataset, treating topics as hierarchical folder categories (`category/subcategory`) with drag-and-drop categorization, untagged document bucket, and full category creation/rename/delete lifecycle.
- **Multi-File Uploads & Direct OS Ingestion**: Multi-file batch uploads supported across the "Add resources" modal dialog and native OS drag-and-drop directly onto sidebar trees, content areas, and breadcrumb crumbs.
- **Smart Placement Dialog & Persistent Notification**: Added interactive post-ingestion placement dialog with smart context suggestions (suppressing raw text inputs by default unless creating a new folder) and persistent toolbar notification bell (`.tb-placement-notify`) for deferred confirmations.
- **Concept Graph Physics & Visual Overhaul**: Spatial multi-graph separation prevents center clutter for disconnected components; 100% increased node spacing with click-to-separate radial blooming; data-volume-scaled node radiuses (60% reduced default base); interactive context minimap; glowing hover highlights for closest connected neighbors.
- **Responsive Mobile Navigation**: Shell upgraded with an adaptive mobile bottom navigation bar for high-priority shortcuts and a slide-over burger side drawer for the complete portal menu.
- **Practitioner Consult AI Opening Briefing**: Consultation sessions automatically synthesize and display an opening AI clinical briefing summarizing patient profile, intake responses, labs, and history strictly up to the consultation point in time.
- **In-Flight Ingestion Halting & Immediate Eviction**: Added right-click context menu and table action button controls to abort running background ingestion jobs (`POST /api/ingestion-jobs/{id}/stop`), evicting them from worker queues and purging staged assets immediately ([v15/13](v15/13-stop-ingestion-context-menu.md)).
- **Domain-Mindful Tagging & Concept Graph Quarantine**: Pre-classification pipeline segregates administrative and marketing files from clinical extraction, preventing practice business copy from polluting clinical knowledge graphs or misclassifying into medical specialty tags ([v15/15](v15/15-domain-mindful-tag-and-concept-extraction.md)).
- **Real-Time Maintenance Progress Streaming**: Dual-mode Server-Sent Events (SSE) streaming progress bar (`/api/maintenance/stream`, `/api/maintenance/status`) for Relink and Consolidate graph operations, with a sticky floating top progress banner across page reloads and an interactive modal controller ([v15/16](v15/16-relink-and-consolidate-progress-bar.md)).
- **Unified Multi-Select & Rubber-Band Drag for Folders & Categories**: Full 2D canvas rubber-band marquee multi-selection over documents, folders, and categories simultaneously, with modifier toggles (`Shift`/`Cmd`/`Ctrl`), itemized bulk context menus, and coordinated Move, Privacy, and Delete batch actions ([v15/14](v15/14-library-mouse-block-multiselect.md), [v15/17](v15/17-folder-and-category-multi-select.md)).
- **Library Icon & Folder Size Toggle**: 3-tier density switch (**Large** [default], **Medium**, **Small**) with dual-access controls (toolbar segmented pill with custom SVG sizing icons + canvas context menu), local storage persistence (`admin-library-icon-size`), and responsive multi-view CSS density adaptation across Icon Grid, List Table, and Miller Columns ([v15/18](v15/18-icon-and-folder-size-toggle.md)).
- **Late-Cycle System Drift & Architecture Reconciliation**: Formal reconciliation specification documenting architectural divergence between early assumptions and live implementations across ingestion, domain isolation, maintenance SSE, multi-selection, and visual density ([v15/19](v15/19-v15-late-cycle-system-drift-and-reconciliation.md)).
- **Responsiveness Bugs, Experience Gaps & Placement Real-Time Sync**: Fixed real-time desynchronization bug where deferred placement notifications persisted after document/folder deletion; added individual card dismissal in placement dialog; resolved modal viewport overflow via flex-column scrolling in `Dialog.svelte`; polished mobile layouts across library studio, public navigation hamburger alignment, consult chat thread stack, and file upload intake ([v15/20](v15/20-responsiveness-experience-gaps-and-placement-notification-fixes.md)).
- **Nature & Botanical Landing Pages Rebuild & Practitioner Flow Fix**: Rebuilt public landing and directory pages with an organic nature & leaves theme; preserved ambient falling leaves with emerald botanical palette; completely stripped all background boxes/tiles from the logo mark for a pure vector presentation; streamlined practitioner discovery with responsive clinical cards, a 3-stage care timeline, and a dedicated provider platform section; overhauled "For Practitioners" (`/join`) into an extensive guidance hub; guaranteed clients never see AI by positioning intelligence as a behind-the-scenes copilot so no information is missed; purged "herbal" phrasing in favor of functional medicine and peer-reviewed literature; codified practitioner sovereignty over client-specific phased protocols (practitioner decides what is implemented and when); added `protocol` entry kind to clinical vault and patient context; harmonized public CSS and theme tokens across all public pages ([v15/21](v15/21-botanical-landing-pages-and-practitioner-flow-rebuild.md)).

## 2026-11-05 — v14, settings agent models, token analytics & chart overhaul

See [v14/README.md](v14/README.md). Overhauled the usage charts and admin Settings page: replaced the crude 64px sparkline with a professional, interactive SVG chart component (`UsageChart.svelte`) featuring smooth Bézier curves, gradient area fills, formatted axes, and hover crosshair tooltips. Added comprehensive per-agent tracking across all 6 AI team roles (Reader, Graph Builder, Embedder, Answer Engine, Reasoner, Checker), surfacing assigned models, providers, and prompt/completion token spend in both Table and Graph views controlled by a toggle.

## 2026-11-05 — v13, private-route redesign

See [v13/README.md](v13/README.md). Redesign the admin/practitioner/client portals following app CSS conventions: tokens in `app.css` under `.portal` and `.portal-{role}` (no `surface.css` override file), per-role palettes (Nordic teal for practitioner, midnight indigo for admin, berry rose for client), falling leaves on the rail, floating rounded-canvas shell (`.portal-main`), unified `.detail-head` header across all pages including Library, modern compact right-click context menu, and polished modal dialogs.

## 2026-11-05 — v12, private-route (dashboard) repaint

See [v12/README.md](v12/README.md). Direct instruction: the admin, practitioner and client portals looked stale; repaint to a modern, professional look. Token-driven and scoped to `html[data-surface='app']` so public routes are unchanged: solid surfaces (no glass), new slate sidebar with user card, white page header, card-based home pages, boxed inputs with focus ring, per-portal accents (rose / teal / indigo).

## 2026-11-05 — v11, landing page + public nav redesign

See [v11/README.md](v11/README.md). Direct instruction: redesign the
landing page, with copy about professional practitioners who, helped
by AI tuned only to a knowledge base, can help more — client-facing
copy first, practitioners second. The old hero and trust-pillars
section were written in the practitioner's voice; rewritten client-
first, with a new dedicated "For practitioners" section near the end
carrying the "help more" pitch directly to practitioners instead of
interleaving it earlier. Added three new SVG illustrations (a
knowledge-graph motif, a grounded/verified-book motif, a practitioner-
plus-AI motif) in a new `web/src/lib/components/art/` folder, drawn in
the same stroke-and-soft-fill style the existing icon set already
uses. Redesigned the navbar: an underline-wipe link hover, and —
direct instruction — the logo mark no longer sits in a background box
(it was in a red one). Also relabeled the client-signup CTA from a
generic "Get started" to "Sign up as a client," after a live report
that the client path through the site, while real, wasn't named
anywhere a visitor could see it.

## 2026-11-05 — v10, production drift against v9's codebase-only picture

See [v10/README.md](v10/README.md). Implementing v9's candidates A
(Anthropic prompt caching) and B (parallelize the ingest Reader call)
and investigating candidate F (raise `INGESTION_CONCURRENCY`) per
direct instruction meant SSHing into the production VPS for the first
time this spec series has done that, rather than reasoning from the
codebase alone. Three things didn't match what the code implied:
candidate C's "formalize the local embedder" framing was already
half-wrong (`EMBEDDER_FORCE_LOCAL=true` is already the live, deliberate
production config, not a fallback default waiting to be flipped — and
Nebius's embeddings endpoint is still returning `402 insufficient_quota`
on a direct test, so there's no live "choice" being made at all right
now); candidate F's real constraint is the VPS itself (2 vCPUs, a
single gunicorn worker serving all live traffic, embedding already
CPU-bound local inference) rather than anything in the code, and is
recommended against on this box; and two minor operational loose ends
(a stale `clinic.service.bak` unit file, no git checkout on the deploy
box) were found and recorded, not fixed. A and B are implemented and
deployed to production, verified via a clean graceful reload and a
healthy health check.

## 2026-11-04 — v9, backend pipeline latency brainstorm (spec only, not implemented)

See [v9/README.md](v9/README.md). Direct request: make the backend AI
pipeline (ingest + consult) at least 30% faster, same-or-better
accuracy, free tools only, same API contract where one exists — "find
the best one" rather than build several. Read the real ingest/retrieval/
reasoning call sequence end to end before proposing anything (no
guessing), found five real candidate levers, and recommends a combined
package of the three that are free, zero/near-zero accuracy risk, and
need no API-contract change: Anthropic prompt caching on every role's
static system prompt (production is currently on the Anthropic
provider, confirmed live, and implements no caching today), running the
ingest Reader call concurrently with chunking+embedding (independent
work currently run sequentially for no reason), and formalizing the
already-live local embedder (currently only an undocumented emergency
fallback, active in production right now because of a past Nebius
billing outage) as the deliberate default. Spec only, per instruction;
implementation needs a live before/after timing run to actually claim
the 30% target, not an estimate.

## 2026-11-04 — v8, full UX/UI redesign (implemented, live-verified in production)

See [v8/README.md](v8/README.md). Direct request, assembled from a
rapid sequence of messages treated as one combined brief: redesign
layout and UX across the whole app (keep only color/branding), rebuild
the Graph view lightweight, rebuild the landing page with animation and
a practitioner highlight, support an optional admin↔practitioner dual
role, add EU legal/disclaimer pages, and build out the practitioner
profile page's forms. Spec first (one single file, per explicit
instruction overriding the v7-style multi-file convention), then
implemented in one pass on explicit follow-up instruction ("implement
them all, do not ask me for phases"). Shipped via PR #103, merged and
deployed, health-checked live.

## 2026-11-04 — v7, full UI/UX redesign (spec only, not implemented)

See [v7/README.md](v7/README.md). Direct request: redesign the whole
app — landing page and all three portals — to be interactive, user-
friendly, modern, and professional. Per explicit instruction ("create
the specs first, do not implement"), this is scoping/design
documentation only — nothing built. User's explicit choices: all four
surfaces in one combined spec (not staged by surface), keep the
current brand/palette and modernize execution rather than rebrand, and
prioritize micro-animations/transitions, onboarding/guided flows, and
a command palette as the interactivity additions. 8 files: an
overview, design-system foundations, one spec per surface, a
cross-cutting interactivity spec, and an 8-phase implementation plan
(design system → landing page → admin Library → rest of admin →
practitioner → client → command palette → onboarding), each phase its
own independently reviewable/deployable PR per this repo's existing
norm.

## 2026-11-04 — v6.20, Library sort, concepts-stat bug fix

See [v6.20/README.md](v6.20/README.md). Sort by name/date-ingested
across every document view; checked the data model before adding a
third "date uploaded" option and found no second timestamp exists to
back it (a document's upload and ingest times are the same fact in
this system). Also fixed a real pre-existing bug found live: the
Library tab's "N concepts" stat read a field name `store.graph_stats()`
never actually returns, silently showing 0 regardless of the real
entity count since the line was first written.

## 2026-11-04 — v6.19, local-embedder OOM fix, menu reliability rewrite

See [v6.19/README.md](v6.19/README.md). Two live production incidents:
a 502-causing OOM crash loop, root-caused via `journalctl`/`dmesg` to
`LocalEmbedderClient.embed()` running an entire large book's passage
list through one unbatched CPU forward pass (fixed: batched at 32,
independent of the ingestion queue's own concurrency cap, which was
not the actual cause despite being the natural first suspect given
prior OOM history); and `Menu.svelte` rewritten off the native
`popover` attribute onto explicit Svelte state after a live report it
didn't open on click — it now gates core per-document actions across
every Library view, so removing any dependency on Popover API browser
support was judged worth the extra code.

## 2026-11-04 — v6.18, Graph view visibility/sizing/perf/zoom controls

See [v6.18/README.md](v6.18/README.md). Four pieces of direct/live
feedback on the Graph view in one pass: edges that existed in the data
but were rendered with a near-invisible stroke color (not a missing-
connections bug), oversized nodes, no visible scroll/zoom affordance
(added explicit controls + a scrollable container), and real browser
performance cost from unconditional stroke-outlined text labels —
fixed with zoom/hover-gated label rendering past a 60-node threshold,
plus lowering the concept layer's default node limit 150→80.

## 2026-11-04 — v6.17, Table view action parity

See [v6.17/README.md](v6.17/README.md). Closes the single largest gap
`v6.16`'s PM+QA audit deferred: Table view's row actions were View/
Move/Delete only, with no private/public toggle, Edit access, or
uploader assignment, and no visibility into the in-progress ingest
queue at all. Now uses the same "⋮" Menu as Icons/List, a private-doc
lock badge, and staged-item rows with progress/Retry/Discard.
## 2026-11-04 — v6.16, PM + QA audit (two parallel subagents), fixes

See [v6.16/README.md](v6.16/README.md). User asked for a PM pass and a
QA pass over everything shipped today as separate subagents, run in
parallel with no visibility into each other, then reconciled. Highest-
severity QA finding: a double-ingest race (no backend guard against
two jobs for the same staged item) that could report a genuinely
successful ingest as a failure. Also fixed: the Graph view's own
`v6.15` centering fix being itself buggy for large graphs, a blank
search dead-end, folder-move path corruption on move-to-root, a
missing `invalidateAll()`, audit-log entries for nonexistent-document
edits, dead "Kind" filter chips, missing Graph-tab stats, and
undifferentiated concept-graph node colors. Real findings from both
passes were deferred rather than fixed — see `01`'s "Deferred" list,
headlined by Table view's missing action parity with Icons/List.

## 2026-11-04 — v6.15, retry all, graph centering, nav bug, card polish

See [v6.15/README.md](v6.15/README.md). Four pieces of direct/live
feedback: a bulk "Retry all" for the errored-queue-item backlog; a
real root-cause fix for the Graph view not fitting its own viewport
("a mess"); a real bug found in the shared nav rail (`AppRail.svelte`)
where the admin Library item showed as active on every admin page, a
plain prefix-match bug now fixed generally (most-specific-href wins);
and doc-card density/clarity polish (author vs. uploader now visually
distinct by icon and color, tags/forms tightened).

## 2026-11-04 — v6.14, doc-card "⋮" menu, uploader claim/assign

See [v6.14/README.md](v6.14/README.md). Two direct requests: tidy the
doc-card's 5-6 always-visible action icons into a "⋮" dropdown (new
`Menu.svelte`, native `popover`), and let an admin assign who uploaded
a document. Checked the audit log before building the second one —
every "ingest" event's actor is hardcoded to the literal string
"admin" (verified live: 21/21), so there's no real history to backfill
from; shipped as a manual claim/assign instead, per the user's choice
when told that.

## 2026-11-04 — v6.13, knowledge-base graph view

See [v6.13/README.md](v6.13/README.md). Direct request, user chose
"both, as switchable layers" when asked which the graph should show.
New Graph view tab: document/folder layer (client-side, reuses the
Tree view tab's data) and concept layer (the actual typed-relationship
knowledge graph, bounded to the top 150 entities by relationship
degree — production has 7905+). Added `d3-force`/`d3-drag`/`d3-zoom`/
`d3-selection` as dependencies — checked `force-graph`'s own dependency
tree first and chose the four focused d3 primitives over it.

## 2026-11-04 — v6.12, removed the staging/review step

See [v6.12/README.md](v6.12/README.md). Direct request: no more
separate "Staged for review" tab or manual "Ingest" click — every
upload auto-queues immediately, shown as a progress-bar card right in
the Library grid, with a server-side status bar (counts, chars queued,
ETA) and a finalize bell instead of the old auto-popped placement
dialog. Found and fixed a real bug along the way (`'queued'` jobs
invisible to `GET /api/ingestion-jobs/active`) and a real prod backlog
(17 pre-existing staged items, most errored from the Nebius billing
exhaustion) that the new "every staged item shows its real state"
design had to account for rather than assume away.

## 2026-11-04 — v6.11, Library tree-view tab, icon-drift/placement-UX fix

Three separate pieces of direct/live feedback, shipped as three PRs:

- **Tree view tab** (`v6.8/01` addendum) — a new admin Library tab
  showing folders and documents together as a unified tree, defaulting
  to 3 levels deep with a chevron to go further. Built entirely from
  already-loaded `data.sources`/`data.folders` (no new fetch), to meet
  an explicit "<100ms load" requirement.
- **Icon drift + post-ingest placement UX** (found live, with a
  screenshot) — a long doc-card title wrapping into many short lines
  next to the always-visible action icons, stretching the card and
  pinning the icons to its top; fixed with a 2-line clamp + ellipsis.
  Also: finishing an ingest now opens a "Placed in library" dialog
  showing the Reader's suggested folder/tags (editable in place), and
  the completion toast now names where the document landed.
- **`v6.11` — document metadata + view modes** — see
  [v6.11/README.md](v6.11/README.md). A real gap-check against live
  feedback: tags already worked, but content-type classification,
  author display, and "who uploaded this" all turned out to be genuine
  gaps, not just hidden UI — confirmed by reading the ingest pipeline
  rather than assumed.

## 2026-11-03 — admin portal polish, tags, folder tree, HHEM removal

A batch of direct requests, no new spec version (maintenance/UX on
already-shipped features, not new scope):

- **Real folder tree UI** (`v6.8/01` addendum) — the flat folder chip
  row replaced with a real nested, collapsible tree sidebar
  (`FolderTree.svelte`), drag-and-drop to move a document onto a
  folder, prefix-match filtering (select a folder, see its subfolders
  too).
- **Editable tags** (`v6.8/01` addendum) — topics are now admin-
  editable/assignable per document (add/remove chips), not just a
  Reader suggestion frozen at ingest time. New `store.set_topics()` +
  `PATCH /api/sources/{id}/topics`.
- **System health moved to a footer status bar** — the dashboard's
  per-role chip block replaced with a compact, persistent dot-per-check
  bar at the bottom of every admin page (`(admin)/admin/+layout.svelte`),
  hover for the ms/error detail a chip used to spell out.
- **Fixed**: `/api/health`'s embedder check reported "down" with an
  `AttributeError` whenever `EMBEDDER_FORCE_LOCAL` was on —
  `ping_role()` used to reach into `client._client.models.list()`
  directly, which only the openai-SDK-backed client has.
  `LLMClient`/`AnthropicLLMClient`/`LocalEmbedderClient` each gained
  their own `.ping()` now, and `ping_role()` just calls it.
- **Removed**: the local HHEM-2.1-Open anti-hallucination classifier
  (`app/reasoning/checker.py`, `cfg.checker_model`/`checker_threshold`)
  — confirmed unused in the real consult pipeline (`llm_checker.py`'s
  LLM-as-judge has been the active path since `v6.3`); removed outright
  rather than left as dead code. `transformers`/`torch` stay in
  `requirements.txt` for the local embedder fallback, which needs them
  independently.
- Admin rail: Dashboard and Library swapped order (Dashboard first).

## v6.10 — 2026-11-02 (practitioner-owned private knowledge base)

Any Pro practitioner — not just one an admin has flagged with
`can_upload_library` — can upload documents that become part of their
own consults immediately, private to them alone, no admin step. Reuses
`v6.9/01`'s `is_private`/`document_access` enforcement exactly
(nothing new in the retrieval paths), just automated at ingest time:
the uploading practitioner grants themselves access instead of an
admin granting it afterward. Adds `Document.owner_practitioner_id` —
the provenance tag found missing while reading `app/main.py`'s staged-
upload code (`owner` already exists, but only as bookkeeping on the
transient `staged_sources`/`ingestion_jobs` tables, never written onto
the resulting `Document`). A new, parallel set of routes
(`/api/me/knowledge/stage*`, `DELETE /api/me/knowledge/{id}`) rather
than a flag on the existing `can_upload_library`-gated ones, so that
permission's meaning doesn't change. Diverges from the shared-library
path on folder suggestion (skipped) and deletion (the owning
practitioner can delete their own via the new route). Found and closed
in review: the new personal-ingest route's `replaces` parameter is
now checked against document ownership before deleting — the existing
shared-library promotion route has the same shape with no equivalent
check, a pre-existing gap flagged but out of scope to fix here. The
admin-Library "Owner" facet from the spec (to keep personal uploads
from diluting the default shared-library view) is not yet built — the
backend tag (`owner_practitioner_id`, already on every `_CARD`
response) is there for it when that UI lands.

## v6.9 — 2026-11-02 (private knowledge base, per-practitioner access)

Admins can mark a document — or a whole folder (`v6.8/01`) at once, via
bulk-select — as private, invisible to every practitioner's RAG results
except the specific ones explicitly granted access. A new core-store
`document_access` table (admin-controlled, so it does not live in a
per-practitioner vault schema the way `source_weights` does). Enforcement
has to cover three separate retrieval paths a private document could
otherwise leak through: seed search, every graph-traversal hop, and the
general-lookup pgvector fast path. States explicitly that "privatize a
folder" is a one-time bulk action, not a persisted folder-level policy —
the same tradeoff `v6.8/01`'s string-prefix folder model already accepts.

## v6.8 — 2026-11-02 (library folders; citation deep-link)

Two direct feature requests. `01` (folder/subfolder organization over
the knowledge library, `Document.folder_path` as a plain string prefix
— not a separate node type — with the Reader suggesting a path the same
way it already suggests topics; the admin's placement is always final)
is implemented: `app/graph/store.py`/`app/ingestion/pipeline.py`/
`app/main.py`, plus a folder facet row, per-card folder field, and a
rename action on the admin Library page, and a read-only folder column/
filter on the practitioner knowledge page. `02` (clicking a citation on
a generated answer opens the library in a new tab at that exact document
and passage/page) is also implemented: the admin and practitioner
library viewers were promoted from client-side dialogs to real routed
pages (`/knowledge/[id]`, `/admin/[id]`), each taking a `?locator=` that
scrolls to and highlights the exact passage, or opens a PDF at the exact
page via `#page=N`. Admin/superadmin CRUD on accounts and the
practitioner library viewer this builds on both already shipped (`v6.6`,
`v6.7`) — noted as baseline, not re-specced.

## v6.7 — 2026-09-16 (SEO/GEO; practitioner-owned questionnaires; portal UX batch)

Same day as `v6.6`'s audits, a run of direct feature/UX requests.

SEO/GEO: the public pages had only a bare `<title>` — no meta
description, canonical, Open Graph/Twitter tags, structured data,
sitemap, or llms.txt. Added a shared `Seo.svelte` (indexable content
pages get real descriptions; pure utility pages are `noindex`),
`Organization`/`Person` JSON-LD, a branded OG image, `sitemap.xml`
(prerendered, enumerating every practitioner), and `robots.txt`/
`llms.txt` for GEO (explicitly naming GPTBot/ClaudeBot/PerplexityBot/
etc., since that's the convention those crawlers look for even though
the existing blanket allow already covered them). Found and fixed the
same day: the three new root-level static files were being served as
the SPA shell instead of their real content — `app/main.py`'s
`_WEB_ROOT_FILES` allowlist didn't know about them.

Practitioner-owned questionnaires: previously one global admin-curated
questionnaire, shared by every practitioner's clients. Added
`questionnaires.practitioner_id` (NULL = admin default), scoped the
"only one active" invariant per-owner instead of globally, and added
explicit activate/deactivate (previously only implicit via creating a
new version). New practitioner-facing builder (Pro-only), mirroring the
admin one. Same-day follow-up request: practitioners can view the site
default (read-only) alongside their own, not just their own. A
`/code-review` pass before shipping caught a real gap: the auth check
backing the new practitioner library-source viewer (below) initially
let *any* practitioner through, not just Pro accounts — tightened
before merge.

Portal UX batch: notification badges on the practitioner nav (unviewed
intake, new contacts — both already tracked server-side, just not
surfaced) and a per-client marker on the Clients list; practitioner and
client portals drop their `.container` width cap (public pages
untouched, consistent with `v6.6/03`'s gutter-fix-then-revert there);
practitioners gain a real library-source viewer (text or original PDF),
not just weight adjustment; admin/practitioner/client dashboards gain
real quick-action tiles instead of raw stat dumps or static copy
(client dashboard's Health record tile didn't exist before — that
feature, `v6.5`, had no dashboard entry point at all); icons extended
from admin-only (`v6.6/03`) to practitioner and client action buttons
too.

**Why:** all of this was requested directly by the user across a single
session, not found incidentally — SEO/GEO, then questionnaire ownership,
then a rapid sequence of portal-polish requests (badges, width, library
viewer, dashboards, icons) that landed together since several touch the
same practitioner-layout file.

## v6.6 — 2026-09-16 (client and superadmin portal audits; public-page layout)

Two structured "act as a real user" audits run against the live app.

Client-portal audit: the wearables page showed a plain "Connected" chip
and a "N connected" dashboard count indistinguishable from a real
integration, even though `app/wearables.py`'s own docstring says
post-connect data is fixture, not a live vendor pull — fixed with an
honest "Coming soon" state (backend OAuth plumbing untouched). The
questionnaire page ignored its own typed schema (text/number/date/
choice/multi_choice, options, theme) and rendered every question as a
plain textarea — fixed with type-aware inputs, theme grouping, and a
progress bar. One finding left open, pending a product decision: a
client has no visibility at all into what their practitioner discussed
or decided via the AI consult tool.

Superadmin-portal audit: a real Postgres `audit_events` trail was being
written on every sensitive admin action (practitioner approve/reject/
suspend, admin create/role-change/suspend) with no endpoint or page
ever reading it back — fixed with a paginated read endpoint and a
second Audit-page section. Admin-account and client-account management
both existed on the backend with zero UI — both fixed, the Admins tab
now also gated to `session.admin_role === 'superadmin'` on the
frontend since a plain admin could otherwise see fully-interactive
controls that just 403'd. **A real auth-enforcement gap was found while
wiring up client suspension**: `app/auth.py`'s client login path and
`require_client` never checked any active/suspended flag for the
client themselves (only for their practitioner) — a suspended client
could still log in, and an already-logged-in one kept full access
until their session cookie expired. Fixed with a live DB check on every
request, the same pattern already used for admin role enforcement.
Also fixed: a questionnaire-builder bug that silently flattened typed/
themed questions to plain text on every edit; a missing health-status
panel on the admin dashboard; a practitioner-table search box and
client-count column; UI triggers for the previously curl-only
`/api/relink` and `/api/consolidate` maintenance routes.

A separate, unrelated fix — the public navbar and practitioner-
directory grid were capped at the same 78rem reading-width used for
actual body text, reading as dead margins on wide screens — was shipped
same day, then reverted at user request a few hours later. The
implementation approach (and a CSS-specificity pitfall hit and fixed
along the way) is kept in `v6.6/03` for reuse if wanted again; the live
site is unchanged from before this entry on that specific point.

**Why:** both audits were requested directly ("act as a user/client...
identify the gaps", then the same for superadmin) rather than found
incidentally — a deliberate sweep for gaps neither user-reported bugs
nor code review had surfaced yet.

## v6.5 — 2026-09-15 (lab intake; three-deployment model routing; consult page hardening)

Lab intake: practitioners and clients can both record patient data
(labs, conditions, medications, notes, history) — `get_patient_context()`
had read these fields since it was written, nothing ever wrote them.
Privacy-scoped: a client only ever sees/deletes their own self-reported
entries, never a practitioner's private notes about them.

Model routing spread across three deployments: a dedicated Qwen3-32B
endpoint (Reader/Graph-builder/Checker-LLM), Kimi-K3 routed to Nebius's
EU-west2 region (Reasoner/Answer Engine — the only model that region
serves at all), a dedicated Qwen3-Embedding-8B endpoint. Two real
compatibility bugs found and fixed: the dedicated Qwen3 deployment
needs a different thinking-disable mechanism than Kimi (and inlines
its `<think>` block in a way that would've broken strict JSON parsing
outright), and its `max_tokens` ceiling is far lower than the shared
catalog's. Kimi-K3 confirmed consistently slower than Qwen3-235B in
paired live trials — a deliberate residency-vs-speed tradeoff, not an
oversight.

Three consult-page bugs found and fixed live: `general_lookup`'s "How
it searched" dumping the full conversation history instead of the
actual question; auto-selecting the first client and losing the
selection on refresh; and a real regression from fixing that —
the sidebar going entirely unclickable on first arrival, caused by an
uncaught error inside a `$effect` breaking the rest of the component's
reactivity. See [`specs/v6.5`](v6.5/README.md).

## v6.4 — 2026-09-14 (consult page as a chat interface; hallucination fix)

Consult page rebuilt as a GPT/Claude-style chat interface — persistent
sidebar (searchable clients, calendar-badge conversation history, a
patient info widget), a bottom-pinned composer, markdown rendering, a
closed-by-default sources accordion, a mode toggle. Two live UI bugs
found and fixed along the way (a CSS grid/flex overflow, 0-turn ghost
sessions in the history list).

Also a real hallucination bug, found live: a question about bloating
got an answer built from topic-adjacent context that never actually
covered it. Fixed in the Reasoner's system prompt (explicit: topic-
adjacent isn't "covers the question"), verified live. Also fixed two
citation-parsing bugs found while verifying it — an inflated `sources`
list, and grouped citation brackets (`[K1, K3]`) silently missed by
both the server- and client-side citation matchers. See
[`specs/v6.4`](v6.4/README.md).

Same day, separate change: the Checker got a small-LLM-as-judge
alternative (`app/reasoning/llm_checker.py`), replacing the local HHEM
classifier as the default — 1.2-6.5s/call verified live, versus HHEM's
28-77s. `run_check` is back to `true` by default. See
[`specs/v6.3`](v6.3/README.md).

## v4.2 — 2026-09-09 (library directory browse; ingest modal; Library/Staged tabs; full-document grading)

Same day as `v4.1` below, later still — a run of follow-ups to the
DMOZ-style library request from earlier the same day, detailed in
[`specs/v4/05-post-launch-additions.md`](v4/05-post-launch-additions.md#library-browse-the-ingest-modal-and-a-librarystaged-tab-switch):

- **Ingest is now a modal**, not a permanent rail panel: a "+ Add
  resources" button on the library opens the upload/paste/scrape tabs in
  a `Dialog` (which gained an optional `wide` variant), closing itself
  automatically once staging succeeds.
- **Library browse redesigned as a directory**: with no search and no
  category picked, the library shows a grid of category tiles (one per
  `Topic`, with a document count) instead of an inline chip row —
  matching the https://dmoz-odp.com/ shape referenced in the request.
  Picking a tile (or typing a search) swaps to a breadcrumb, a Kind
  facet row standing in for "subcategory," and the results table. Same
  caveat as the original DMOZ pass: Neo4j has no real category hierarchy,
  so this is a presentation change over the existing flat `Topic`/`Kind`
  facets, not a new data model.
- **Library and Staged are now tabs of one panel** (with a live count on
  the Staged tab), replacing an intermediate cut that had split them
  across the rail and the main column. Fully separates the two action
  lists — Ingest/Discard (staged) vs. Regrade/Remove (library) — that
  this page kept getting reported as confusing when they sat next to
  each other.
- **Reader grading now reads the whole document**: the `text[:20000]`
  cap that H8 (see `v4` entry below) had only made *visible* is now
  removed outright, at explicit request ("read them all, no partials").
  `truncated`/`reader_truncated` is gone end to end — `llm.py`,
  `knowledge.py`'s write/read, `main.py`, and the admin chip — since the
  condition it flagged can't happen anymore. Tradeoff: a source whose
  text exceeds the Reader model's context window now fails ingest
  outright instead of silently grading a partial read; not yet hit in
  practice.
- **Bug fix**: the audit-log preview on the Knowledge page read
  `a.created_at`, a field `AuditEvent` nodes never had (the real one is
  `a.ts`) — every row rendered as `"{action} — "` with nothing after the
  dash.
- **Audit history moved to its own page** (`/admin/audit`, new AppRail
  nav item), showing every returned event (Who/Action/Detail/When) in a
  real table instead of a hardcoded 6-row preview wedged into the
  Knowledge page's rail. Fixes the bug above in the same pass, since the
  rendering code moved wholesale.
- **Admin layout now uses the full content width**: dropped the shared
  `.container` (`max-width: 78rem`, tuned for the public site's prose
  pages) from the admin shell only, after it left growing empty gutters
  on the Knowledge page's directory grid and tables on anything wider
  than a laptop.

## v4.1 — 2026-09-09 (CI/CD, chunked uploads, staged-source review queue, layout fixes)

Same day as the `v4` entry below, later in the day — three unrelated
pieces of post-launch work, detailed in
[`specs/v4/05-post-launch-additions.md`](v4/05-post-launch-additions.md):

- **Automatic deploy**: pushing to `main` now builds, syncs, and restarts
  the service automatically (`.github/workflows/deploy.yml`), gated by a
  Python-syntax + `npm run check` job. A PR into `main` runs that same
  check for review signal, but the deploy step itself only ever runs on
  an actual push to `main`.
- **Chunked upload, up to 200 MB**: `app/uploads.py` streams a large file
  to disk in pieces instead of buffering the whole thing in memory —
  `clinic.service` caps the process at 500 MB, and Neo4j's JVM already
  takes most of what's free. Used by both admin source ingest and client
  file upload; the existing 20 MB single-request routes are unchanged,
  kept for small files and API/script callers.
- **Staged-source review queue**: builds
  [`specs/v3/18-document-ingest-upgrade.md`](v3/18-document-ingest-upgrade.md)'s
  "staged uploads" in full — written, never implemented until now.
  Upload (drag-and-drop, with a live PDF preview), paste text, or enter a
  URL to scrape; each lands in a reviewable staged list (no Reader call,
  no Neo4j write yet), then ingest all selected at once or one at a time.
  Stores page-structured text (not the flat text column the original
  spec proposed), so a staged PDF keeps real per-page citations after
  promotion. The scrape path fetches the page, strips markup, then runs
  a bounded Haiku extraction pass whose only job is discarding chrome —
  navigation, headers, footers, ads — never summarizing or rephrasing
  the content it keeps.
- **Layout**: a shared rail-plus-main-column CSS utility, fixing
  single-column stacking on the admin Knowledge page (flagged directly
  as "annoying to look at"), the practitioner Dashboard, and the
  practitioner client-detail page.
- **Bug fix**: the admin Knowledge page's graph-stats line
  (`data.graph.node_count`/`edge_count`) read field names that don't
  exist on `GET /api/graph`'s real response — always showed 0 regardless
  of the graph's actual state. Fixed to read the real fields
  (`concepts`/`mentions`).

## v4 — 2026-09-09 (post-deploy fixes: PM/QA/Clinician review, 42 of 44 findings fixed)

Same shape as [v2.1](#v2.1)'s precedent: corrections made after `v4` (the
SvelteKit rewrite) went live (commit `5e0c14f`, 2026-09-02), tracked here
rather than waiting for `v4/` to be formally cut as the current version per
[specs/README.md](README.md)'s own versioning rule — that cut still hasn't
happened; [`specs/v4/04-known-issues.md`](v4/04-known-issues.md) flags it
explicitly as a separate, unresolved process gap.

A PM/QA/Clinician-lens code review of the full deployed app (`app/` +
all four SvelteKit portals) produced
[`specs/v4/04-known-issues.md`](v4/04-known-issues.md) — 9 Critical, 12
High, 18 Medium, 5 Low findings. 42 fixed same-session, each its own
commit; M7 was retracted on closer check (it matches
[specs/v2/03-website.md](v2/03-website.md)'s spec, not a bug); M18
resolved as a side effect of C9's fix; M1 only partly fixed. Full detail,
including exact file:line references and what each fix does, lives in the
findings doc itself rather than duplicated here.

**Critical (live security/access-control defects, or a flagship feature
completely non-functional):** an unapproved/rejected practitioner could
pay for and use Pro features before admin review; the anti-hallucination
verdict badge always showed the wrong state; citations were captured by
the backend but never rendered — the `[S1]`/`[S2]` markers were dead text;
a flagged ("weak"-verdict) answer reached the permanent patient record
with no trace it was flagged; a practitioner's personal source down-weight
was bypassed during graph traversal; self-serve client signup always
400'd — the site's primary conversion path could never complete;
unauthenticated practitioner-signup photo upload had no validation
(stored-XSS risk); switching clients mid-consult could attribute one
patient's answer to another with no label; a demoted superadmin kept
elevated access for up to 12h (stale session, not re-checked live).

**High:** the admin library lost its delete/regrade UI in the rewrite;
uploaded client files could never be opened again by anyone; Stripe
redirects pointed at retired pre-rewrite pages; multi-turn consult history
never actually carried forward (every question started a new session) and
deep-linked past sessions weren't replayed; an unset
`VAULT_ENCRYPTION_KEY` silently corrupted stored API keys across a restart
with no fail-closed check; "save session summary" had no UI entry point;
non-PDF/non-text uploads were silently ingested as garbled "sources"
instead of rejected; long sources were graded from a truncated read with
no indication; no password-strength check at any account-creation path;
the librarian's reasoning was captured but never shown; no login rate
limiting; a consult-stream failure only surfaced for one exception type.

**Medium:** suspended/rejected practitioners' contact form and admin
re-approval path; a failed consult left its progress UI stuck "running";
no way to cancel a consult stream on navigate-away; questionnaire editing
had no UI; wearable connections had no disconnect; client file-upload
errors were swallowed to a generic message; unbounded `per_page`; a few
unhandled-exception-to-500 gaps (profile field parsing, `_json_call`,
blank consult questions billing the full pipeline); dashboard tiles using
emoji icons / static copy instead of the shared `Icon` component and real
status; Pro-gated nav items not marked as gated; a self-flagged filter
bug in this same review's own admin-library redesign; a transient
logged-out nav flash.

**Low:** an inconsistent post-login redirect fallback; no email-format
validation; an inconsistent destructive-action confirmation pattern
(native `confirm()` vs. the app's `Dialog` vs. none); dead `type="submit"`
markup; a questionnaire-submit page not refreshing its own persisted state.

## v3 — 2026-08-17 (bounded AI-answer revision, reachable Summariser, Material Design 3) {#v3}

Prompted by "can we make the agents talk to each other?" A three-agent
(PM/Analyst/Architect) review of the seven-role AI pipeline
([07](v3/07-ai-team.md)) concluded general agent-to-agent messaging isn't
warranted — the fixed pipeline's auditability (each role's input/output is a
reviewable code-level contract, e.g. the Librarian is structurally blind to
source grades) is the actual product value, and a framework like LangGraph
or CrewAI would be disproportionate for seven plain functions in one file.
It did find one real gap, one orphaned feature, and a few security items,
all closed here:

- **Bounded Checker → Specialist retry** ([07](v3/07-ai-team.md),
  [08](v3/08-api.md)): a `weak` verdict previously went nowhere — the flawed
  answer shipped with a badge and the Checker's own `unsupported` list was
  never acted on. Now triggers exactly one revision attempt, hard-capped in
  the route handler, never left to the model to extend.
- **Summariser reachable**: fully implemented since v1 (`summarize_session()`
  in `app/llm.py`, a `session_summary` vault entry kind), never wired to a
  route — an orphaned feature, not a deferred one. New `POST
  /api/me/clients/{id}/sessions/{session_id}/summary`.
- **Error handling added to the consultation path** — previously the only
  LLM call site with no try/except; an Anthropic API failure now returns a
  structured 502 instead of an unhandled exception.
- **Two hardcoded fallback secrets fixed**: `session_secret` and
  `neo4j_password` in `app/config.py` silently defaulted if unset, the same
  failure shape already documented for `VAULT_ENCRYPTION_KEY` but not
  itself flagged until this review. Both now fail closed in production
  ([10](v3/10-security.md)).
- **HTTP `QUERY` method**, experimental: adopted on three filter-heavy read
  endpoints (practitioner directory, admin roster, library source search),
  `POST` kept as fallback since it's a still-draft HTTP method not yet
  universally proxied ([08](v3/08-api.md)).
- **Material Design 3**, via Google's `@material/web` component library —
  this project's first real external dependency and first build step
  (`npm` + Vite, [11](v3/11-operations.md#build-step)). Presentation-layer
  only: no information architecture changed, so [03](v3/03-website.md)
  through [06](v3/06-client-portal.md) carry forward from v2 unedited. See
  [15 · Design system](v3/15-design-system.md) for what's replaced (buttons,
  fields, menus, dialogs, snackbars, chips) and what isn't (the sidebar
  shell, kept hand-built and re-themed).

- **Live agent-progress toast**: `POST /api/me/consult` becomes an SSE
  stream reporting which of the seven roles is currently running and a live
  cumulative token count (from the Anthropic response's real `usage`
  figures, not an estimate), rendered as a persistent `md-snackbar` during
  the request ([08](v3/08-api.md#live-progress-stream),
  [15](v3/15-design-system.md#live-agent-toast)). Granularity is per-agent-
  call, not per-token — true token-by-token would mean switching every role
  to streaming completions, out of scope here.

**Explicitly deferred**, real findings from the same review not bundled into
this release: a Librarian empty-result fallback UX (suggest broadening the
grade threshold, nudge an admin to add a source), and a Reader/Indexer
shared-context pass to reduce topic/concept vocabulary drift. See
[v3/TODO.md](v3/TODO.md) for the full sequencing and everything still open
from v2.

## v2.14 — 2026-08-14 (responsive/overflow fixes; password visibility toggle; login validation; consultation-list polish)

- **No horizontal overflow, site-wide.** Added a global guard
  (`html`/`body { overflow-x: hidden }`, `overflow-wrap: break-word`,
  `img/svg/video { max-width: 100% }`). Found and fixed the actual bug
  behind two layouts not collapsing on narrow screens: `consult.html` and
  `client-detail.html` set `grid-template-columns` via an inline `style=`
  attribute, which always wins over a stylesheet rule regardless of
  whether its `@media` query matches — so the existing mobile-collapse
  rules never applied to them. Replaced both with classes
  (`.workspace.overview-right`, `.split-rail`) that carry their own
  `@media (max-width: 900px)` collapse.
- **Show/hide toggle on every password field, site-wide** — a new
  `wirePasswordToggles()` in `shared.js` runs on `DOMContentLoaded`,
  finds every `input[type=password]` on the page, and adds an eye-icon
  button that flips it to `type=text`. No per-page markup change needed;
  applies everywhere `shared.js` is already loaded (login, both signups,
  account password change, profile's API key field, admin's
  practitioner/admin creation forms).
- **Login form**: email now trims on blur (not just at submit) and gets a
  live regex check as the user types — an inline hint appears and submit
  is blocked on an invalid format, instead of only failing after a
  round-trip to the server.
- **Consultation lists show a snippet of the last question.**
  `vault.list_sessions()`/`list_recent_sessions()` now include
  `last_question` (the most recent turn's question, via a correlated
  subquery — no schema change) rendered as a truncated preview on every
  consultation row: Consult's client-overview panel, the dashboard's
  historical-consultations widget, and `client-detail.html`'s
  consultation list all now share the same calendar-icon-plus-snippet
  format.
- The "Phase 2 POC" tag moved out of the sidebar's brand header to its own
  element pinned to the bottom of the sidebar.

## v2.13 — 2026-08-14 (notification badges; dashboard layout widened)

**Dashboards use their available width properly now.** The single-column
stacking from v2.8/v2.9 (a fix for sparse multi-column card grids) went too
far the other way on wide screens, leaving most of the content area empty.
Admin and practitioner dashboards now use a two-column `.layout` (secondary
widgets in a 300px rail, primary content — Pending applications / Historical
consultations — filling the rest); the client dashboard's three stat cards
use a `repeat(auto-fit, minmax(16rem,1fr))` grid instead of a fixed
single column, so they fill the row on wide screens and wrap cleanly on
narrow ones.

**Notification badges** — a small count badge on a sidebar-nav link for
updates the signed-in user hasn't looked at yet, via a new
`setNavBadge()`/`loadAdminNotifications()`/`loadPractitionerNotifications()`
trio in `shared.js`, called from every admin/practitioner page's `load()`:
- **Admin**: badge on Users = count of `pending` practitioner applications
  (`GET /api/admin/notifications`).
- **Practitioner**: badge on Contacts = count of `new`-status contact
  submissions; badge on Dashboard = that count plus unviewed intake
  responses (`GET /api/me/notifications`).
- **Unviewed intake** is new state: `questionnaire_responses.viewed_at`
  (migrated, nullable) is set the moment a practitioner opens a client's
  intake review (`GET /api/me/clients/{id}/intake`, including via Consult's
  overview panel) — `vault.count_unviewed_intake()` counts clients whose
  *latest* response is still unviewed, not just any old unviewed row.
- Explicitly out of scope for now: a per-client-report "unread by the
  client" badge — there's no client-facing view of clinician-authored
  reports yet, so "unread" wouldn't mean anything there.

**Consultation list on `client-detail.html`** now uses the same
calendar-style date marker (large day number, 3-letter month) as the
dashboard's historical-consultations widget, instead of a plain
timestamp — the two lists of the same underlying data now look like the
same thing.

## v2.12 — 2026-08-14 (remaining v2.7 findings closed out — A1-A4, C2, C3, S1-S4)

All 20 findings from [14 · UX findings](v2/14-ux-findings-v2.7.md) are now
resolved.

**Admin:**
- **A1** — saving a questionnaire edit that isn't already the active one now
  asks for confirmation first ("Saving will make this the active
  questionnaire, replacing the one clients currently answer. Continue?"),
  since it silently changes what every client sees.
- **A2** — the active questionnaire is now pinned in its own "currently
  active" card above a "Previous versions" list, instead of one flat list
  where every row looked equally current.
- **A3** — `/admin` (the knowledge-library dashboard) gained the same
  "Admin / …" breadcrumb its sibling pages already had.
- **A4** — the "Account created" credentials panel now renders inside the
  form that created the account (`#np-credentials-slot` /
  `#na-credentials-slot`), not at page-top — adding a practitioner or admin
  no longer reflows Site statistics and the roster list underneath it.

**Client:**
- **C2** — the wearable connect button shows "Redirecting…" between the API
  response and the browser navigating to the vendor, instead of just
  sitting disabled with no explanation.
- **C3** — the no-active-questionnaire empty state now links to Files and
  Wearables, matching the post-submit state's "next steps" links.

**Public/shared:**
- **S1** — public pages (`about`, `directory`, `coach`, both signup flows,
  the practitioner thank-you page) now check for a session on load and
  swap "Sign up"/"Log in" for a single "Go to my dashboard" link when one
  exists, via a new `adaptPublicAuthLinks()` helper in `shared.js`.
- **S2** — `/account` gained a "Back to my portal" sidebar link and its
  logo now points at the signed-in role's own dashboard instead of the
  public directory — previously it was a dead end reachable only by the
  browser's back button.
- **S3** — the mobile (≤900px) sidebar drops the tagline/tag pill so nav
  links surface sooner, and gets an edge-fade mask signaling the row
  scrolls further.
- **S4** — the practitioner thank-you page's copy now says Upgrade is "the
  Upgrade page in your sidebar," matching where it actually lives.

## v2.11 — 2026-08-14 (proactive API-key banner; add-client form open when empty)

Resolves [14 · UX findings](v2/14-ux-findings-v2.7.md) P7 and P9.

- **Consult shows a banner** ("Set your Anthropic API key to start
  consulting") whenever a Pro practitioner has no key on file, as soon as
  the page loads — not only after they've already typed a question and hit
  the 400 from `POST /api/me/consult`.
- **"Add a client" opens by default** on `/practitioner/clients` when the
  list is empty — a brand-new Pro practitioner's single most useful action
  on that page no longer starts hidden behind a collapsed `<details>`.

## v2.10 — 2026-08-14 (documents panel jumps to its session; note vs. report distinguished)

Resolves [14 · UX findings](v2/14-ux-findings-v2.7.md) P5 and P6.

- **Reports & documents rows are clickable** (`client-detail.html`): clicking
  one switches to the Consultations & reports tab, expands that document's
  parent session if it wasn't already open, scrolls it into view, and
  briefly outlines it — previously the panel was a flat, unclickable list
  and finding the source session meant scrolling and matching manually.
- **Clinician note vs. client report now visually distinguished by
  audience**: each gets a left border accent and an explicit "Internal —
  only you can see this" / "Shared with the client" label, instead of two
  identically-weighted textareas side by side with only their heading text
  to tell them apart.

## v2.9 — 2026-08-14 (Consult shows everything about the selected client)

Resolves [14 · UX findings](v2/14-ux-findings-v2.7.md) P1-P4: a practitioner
had to leave Consult to check a client's intake or history, and nothing
linked the two pages together.

- **Client overview panel** on `/practitioner/consult`, next to the ask
  panel whenever a client is selected: their questionnaire answers grouped
  by theme (same data as the intake review tab) and their 5 most recent
  consultations with status — all without navigating away.
- **`?client=<id>` and `?session=<id>` query params**: `client-detail.html`'s
  "Start consultation" button and each session's new "Continue in Consult"
  link now carry real context into Consult, which reads them on load and
  auto-selects the client (and replays that session's transcript into the
  thread if a session id is present) instead of landing on the generic
  picker. Consult also keeps the URL in sync as a client is selected, so
  a consultation-in-progress can be bookmarked or shared.
- **Renamed "Resume" → "Reopen"** on the done/in-progress toggle in
  `client-detail.html`'s session list, since "Resume" now means something
  different (continue chatting in Consult) — the two were easy to conflate
  under one label.

Dashboard layouts also switched from multi-column card grids to a single
stacked column — the grids left visible empty space with only 2-3 cards.

## v2.8 — 2026-08-14 (dashboards for every portal)

Each portal (admin, practitioner, client) gets a `Dashboard` page — an
overview landing screen, first item in that portal's sidebar, and now the
default page after login (`LANDING` map in `static/public/login.html`).

- **Admin dashboard** (`/admin/dashboard`): site stats, a pending-applications
  quick list linking into `/admin/users`, and a knowledge-library summary
  (topics covered, source-topic tags, passages) via the existing
  `GET /api/coverage`.
- **Practitioner dashboard** (`/practitioner/dashboard`): plan/status/API-key
  chips, a contact-submissions count, a client count (Pro), recent new
  contact submissions, and a **historical consultations** widget — each row
  shows a calendar-style date marker (large day number, 3-letter month
  below it) instead of a plain timestamp, linking into that client's detail
  page. Backed by a new `vault.list_recent_sessions()` / `GET
  /api/me/sessions/recent`, joining `sessions` with `clients` for the name
  in one query rather than fanning out per client.
- **Client dashboard** (`/client/dashboard`): questionnaire submission
  status (new `GET /api/me/questionnaire/response`), file count, and
  wearable-connection count, each linking to its own page.
- **Practitioner sidebar reordered**: Dashboard first, Consult second
  (unchanged from v2.7's decision to make Consult the entry point — Dashboard
  now sits above it as the true landing page).
- **Knowledge base weight control** (`/practitioner/knowledge`, from v2.7) is
  now a slider and a number input kept in sync, not a number input alone.
- **Account dropdown icon changed to a lock**, distinguishing it from the
  Profile item's person icon — Account is specifically where credentials
  (password) are managed, a lock reads more accurately than a second
  person icon next to Profile's.

## v2.7 — 2026-08-14 (client history/reports, themed intake, sidebar nav)

Three previously-unspecified feature requests, scoped down before building
([02](v2/02-data-model.md), [04](v2/04-admin-portal.md),
[08](v2/08-api.md)): an admin questionnaire builder with mixed question
types and themes, a themed "Intake review" for practitioners (no AI
synthesis yet — deferred as its own follow-up), and a per-client
consultation history with draft/final clinician notes and client reports.

**Admin — questionnaire builder** (`/admin/questionnaires`): create/edit
questionnaires with mixed question types (text, number, date, choice,
checklist) grouped into themes (`questionnaire_questions.theme`, migrated).
Editing still creates a new version rather than mutating in place, unchanged
from v1's rule. Added `GET /api/admin/questionnaires/{id}` to back the
builder's edit view.

**Practitioner — client detail page** (`/practitioner/clients/{id}`, new):
- *Intake review* tab — a client's questionnaire answers grouped by theme,
  with a free-text clinician-notes box per theme (`intake_notes` table, new).
- *Consultations & reports* tab — past consultations with `in_progress`/
  `done` status (`sessions.status`, migrated), expandable Q&A turns, and two
  documents per consultation — a Clinician note and a Client report, each
  independently draft/final (`session_documents` table, new) — plus a
  Reports & documents panel listing every document across a client's
  sessions.
- Six new practitioner-scoped routes under `/api/me/clients/{id}/...` for
  sessions, session status, documents, and intake notes/notes-save.

**Fixed same day, before any real client data depended on it:** the client
questionnaire's submit handler keyed answers by prompt text; Intake review
reads them by question id. Every answer would have shown "not answered."
Found by a PM-agent UX audit, fixed by keying both sides on question id.

**Navigation redesigned:** page-navigation links moved from the top bar into
a left sidebar on every authenticated/portal page; the account/logout menu
stays in a slim top strip. Auth flows (login, both signups, the
practitioner-signup thank-you page) and the client questionnaire page keep
the plain top bar instead — single-task screens where a persistent portal
sidebar is a distraction, not an aid. Practitioner's default landing page
changed from Profile to Consult.

**Specced, not yet built:** a follow-up UX audit (PM agent → Engineer)
produced [14 · UX findings v2.7](v2/14-ux-findings-v2.7.md) — 20 findings
across all four portals (e.g. "Start consultation" doesn't carry client
context into Consult; `/account` has no way back to your own portal). None
of these are implemented yet; sequencing which ones to build is a separate
decision.

## v2.6 — 2026-08-14 (PM+QA review, all Critical/High findings fixed)

Two independent reviews (PM: user flows and unmet promises; QA: functional
defects and broken links) of the live deployment produced
[13 · Known issues](v2/13-known-issues.md) — 3 critical, 5 high, 4 medium,
3 low findings. All Critical and High findings were fixed and deployed the
same day; email-dependent Medium/Low findings were explicitly deferred (no
email system exists in this codebase, building one was out of scope).

**Fixed — Critical:**
- A suspended practitioner's portal access wasn't actually blocked —
  `require_practitioner`/`require_client` now check live status against
  the database, same pattern `require_admin` already used. Login itself
  now blocks `suspended` accounts too; `pending` still allows login on
  purpose (seeing your own status is wanted behavior).
- `POST /api/clients` could silently overwrite an existing client's
  password with no auth check — closed with a `password_set` flag on the
  vault `clients` row (migrated for existing vaults); a second signup
  attempt on an already-active email now 409s instead of succeeding.
- The Pro consultation feature had no UI to set an Anthropic key anywhere
  — added a key-entry panel to `/practitioner/profile`; `consult.html`'s
  error now links there instead of a bare toast.

**Fixed — High:** the site-wide "Sign up" link now shows a practitioner
picker instead of 400ing; coach pages only show the signup CTA for Pro
practitioners; wearable connect 409s instead of redirecting to a dead
OAuth URL when a provider isn't configured (and the OAuth callback now
redirects back into the app instead of leaving a bare JSON response);
admin-created passwords are shown once in a copyable panel;
`/admin/users` gained a site-stats panel and per-practitioner
client/view/contact counts.

**Fixed — Medium (partial):** real wearable connection state
(`GET /api/me/wearables`, replacing a `localStorage`-only guess) and a
file list on `/client/files` (`GET /api/me/files`).

**Deferred:** everything tied to email/notifications, and hard account
deletion (a separate scope/risk decision). See
[13](v2/13-known-issues.md) for exactly what's still open.

## v2.5 — 2026-08-13 (navigation polish, round two)

- **User menu trigger redesigned**: a circular avatar-style icon + separate
  chevron, not a rectangular button — v2.4 shipped it styled as one more
  `.btn` alongside the nav's other buttons, which read as just another
  action rather than "this is your account."
- **Logo links to your own section**, not `/` — `/admin`, `/practitioner/profile`,
  `/client/questionnaire`, or `/directory` depending which app you're in.
  `/` still exists and still redirects to `/login`, but nothing links to
  it anymore except direct navigation.
- **Status readout moved to a footer** on the admin dashboard, out of the
  topbar.

See [03](v2/03-website.md#shared-navigation-conventions) for the updated
conventions. No API changes — presentation-layer only, same as v2.4.

## v2.4 — 2026-08-13 (navigation polish)

- **Breadcrumbs** on every page with real hierarchy — `/admin/users`, the
  five `/practitioner/*` pages, the three `/client/*` pages. Skipped on
  single-level pages (about, login, directory, …) where a one-item trail
  is noise, not navigation.
- **User menu.** The separate "Account" link and "Log out" button in every
  topbar are now one icon+chevron button that opens a small dropdown
  containing both, rather than two adjacent buttons — see
  [03](v2/03-website.md#shared-navigation-conventions).

No API changes — both are presentation-layer only.

## v2.3 — 2026-08-13 (dedicated user-management page)

- **`POST /api/admin/practitioners`** — admin or superadmin creates a
  practitioner directly, approved immediately rather than entering the
  pending review queue ([04](v2/04-admin-portal.md#1-practitioner-management)).
- **New `/admin/users` page**, split out of `/admin`'s knowledge-library
  dashboard: practitioner list/filter/actions/create for any admin, plus an
  admin-management section (moved from `/admin`, unchanged) visible only to
  superadmin sessions.
- Every practitioner and client page was missing a link to `/account` —
  there was no way to reach password-change from them. Added, along with
  icons on every Account link and Log out button site-wide.

## v2.2 — 2026-08-13 (superadmin hierarchy + a real production leak)

Also same version, more post-deploy corrections.

- **Superadmin/admin split** ([04](v2/04-admin-portal.md#0-superadmin-vs-admin),
  [10](v2/10-security.md)). v2 originally shipped with one undifferentiated
  admin role and no way to create a second admin account — a real gap once
  live, not a hypothetical one. `superadmin` adds exactly one capability
  over `admin`: creating/promoting/demoting/suspending other admin
  accounts. Guarded so the last active superadmin can never be
  demoted/suspended.
- **Fixed a live password-hash leak** ([10](v2/10-security.md#the-leak-that-was-found)).
  `GET /api/practitioners/{id}` — public, unauthenticated — was returning
  every practitioner's bcrypt `password_hash`; eight other routes leaked it
  or `anthropic_api_key_encrypted` to authenticated callers. Found while
  testing the superadmin routes (which had the same bug), fixed the same
  day across all nine routes. Recorded in full per the same "write down the
  leak" precedent v1 set.
- Admin dashboard (`/admin`) got a logout button it never had, and an
  already-logged-in visitor to `/login` now redirects straight to their
  dashboard instead of re-prompting for credentials.

## v2.1 — 2026-08-13 (post-deploy fixes)

Same version, no new scope — corrections made after v2 went live at
https://telehealth.devshorepartners.id, tracked here rather than silently
folded into the v2 entry below since the spec was already "finalized" when
these were found.

- **Retired the rest of v1's UI.** `/` used to serve v1's combined SPA
  unauthenticated; it now redirects to `/login`. The SPA's old
  "Practitioner" tab (patient records, consult) called `/api/patients` and
  `/api/consult`, both retired when v2 shipped — deleted rather than left
  broken, along with the now-fully-unused `app/gate.py` and
  `app/patients.py`.
- **Added `POST /api/auth/change-password`** ([08](v2/08-api.md#any-authenticated-role))
  and an account settings page — v1's shared passphrase had nothing to
  rotate; v2's real accounts needed a way to and none existed until this.
- **Clean top-level page routes** ([03](v2/03-website.md)) replacing
  `/static/public/...`-style URLs, which leaked the on-disk directory
  layout into every link a visitor could see or share.
- **Migrated v1's test patient data** into a Pro practitioner's vault by
  hand (one-off script, not a route) so existing POC demo data stayed
  visible after the cutover instead of being silently orphaned.

## v2 — 2026-08-13

Scope expanded from a single-practitioner PoC to the full multi-tenant
product: a public marketing/directory website, an admin portal, a
practitioner portal (basic + pro plans), and a client portal.

**Why:** the PoC proved grounded, cited RAG answers work. The next step is
the product around it — practitioner acquisition (public directory site),
operator tooling (admin), and self-serve practitioner accounts with paid
tiers (Stripe), sized for 10–20 practitioners.

**What's new vs. v1:**
- Public website: about page, practitioner signup, practitioner directory
  (photo, description, specialties, languages, years of experience,
  consultation price — modeled partly on vibly.io's directory), coach detail
  page with a contact form for a client to request an initial call.
- Multi-tenant practitioner accounts on two plans:
  - **Basic** — public profile only.
  - **Pro** — RAG access with the practitioner's own Anthropic API key, a
    separate patient DB, and the ability to create client accounts. No
    library access (library stays admin-curated).
- Admin portal: practitioner CRUD + plan management, library/RAG management
  (all four v1 LLM roles, not a trimmed subset), questionnaire admin, website
  statistics (traffic, per-practitioner profile views, contact forms sent),
  and per-practitioner patient counts.
- Client portal: intake questionnaire, file upload (lab PDFs etc.), and
  wearable integration (Oura, Whoop, Garmin).
- Stripe billing for the practitioner Pro plan. No client-side payments yet.

**Explicitly still out of scope:** mobile app, employer portal, telehealth
video, booking/scheduling, client-to-practitioner payments.

**Superseded:** [v1](v1/README.md) is frozen as-is; nothing in it was edited.

## v1 — Phase 1 PoC

Initial cut. See [v1/README.md](v1/README.md). Not tracked here in detail —
this changelog starts at the v1 → v2 transition.
