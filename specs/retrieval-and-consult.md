# Retrieval and Consult

The core product loop: a practitioner asks a question about a client (or,
in "Ask the Library," about nothing in particular), the system retrieves
grounding evidence from the shared knowledge library, an LLM writes an
answer citing that evidence, and a second LLM checks every sentence of
the answer against the evidence before it ships. This document covers
that pipeline end to end as it exists in the code today.

## The consult entry point: `POST /api/me/consult`

`app/main.py`'s `me_consult` (around line 3345) streams the whole
pipeline as Server-Sent Events (`text/event-stream`): an `agent_start`/
`agent_done` pair per AI-team call (with that call's real token usage and
wall-clock duration), `answer_delta` events as the Reasoner's text
streams in, and one final `result` event carrying everything the
frontend needs to render — or an `error` event in place of `result` if
something fails mid-stream.

Before any AI call runs:
- The question must be non-empty (400 otherwise — billing/safety reasons
  not to run the pipeline on blank input).
- The client must exist in this practitioner's vault (404 otherwise).
- `retrieval_mode == "turbo"` is server-side gated on
  `practitioners.turbo_mode_enabled`, checked fresh from `core_store`
  every request (not cached on the session), so toggling it off takes
  effect on the practitioner's very next question.

### Patient context assembly

`app/patient/context.py`'s `get_patient_context(practitioner_id,
client_id)` builds a `PatientContext` dataclass from the client's vault
data: `record_entries` split by kind into `conditions`, `medications`,
`protocols`, `recent_labs` (last 10), and a `legacy_notes` bucket for
entries recorded before "condition"/"medication" existed as kinds
(these can't be reclassified after the fact — the module says so
explicitly). It also pulls all `lab` entries, current structured lab markers (`vault.get_clinical_state()`), the full latest questionnaire response (a flat question→answer blob, no character cap), and the list of uploaded document filenames that finished extraction.

`PatientContext.as_query_text()` renders all of this as a text
block used everywhere downstream — seed-query formation, per-hop
relevance judgment, and final reasoning all condition on this, not just
the raw question. Every field is stated explicitly even when empty
("none recorded") rather than omitted, specifically so the Reasoner can
distinguish "checked, nothing there" from "wasn't looked at."

A separate function, `load_relevant_documents(patient, practitioner_id,
query_text, query_embedding=None)`, mutates `patient.uploaded_documents`
in place with the **full `extracted_text`** of every uploaded file that
finished extraction (`extraction_status == "done"`), with no top-k filtering
or character caps so no clinical or lab data is treated as irrelevant. Inside
`me_consult`'s SSE `stream()`, `raw_question` is embedded **once** via
`Role.EMBEDDER` and that single vector is shared concurrently across
`clinical_patterns.relevant_patterns_text` and
`two_stage_discover`/`seed_search.seed` while `load_relevant_documents`
runs in parallel (`ThreadPoolExecutor`), letting the SSE response open
immediately.

### In-Consult document upload & auto-routing

Practitioners can also upload documents (`.pdf`, `.docx`, `.txt`, `.md`,
`.csv`, or images) directly from the Consult composer via
`POST /api/me/consult/upload`:
- Images attached in the composer stay inline (`body.images`) for visual
  questions.
- Documents are extracted via `_extract_pages()` and auto-classified by
  `_classify_consult_upload()` (`Role.CHECKER` JSON classification with
  lab-marker and client-name heuristic fallback):
  - **`client`** (lab reports, test panels, clinical notes, referrals,
    intake forms): ingested immediately into the active client's record
    via `_save_uploaded_file()` so it is available on the next chat turn.
  - **`library`** (research papers, textbooks, clinical guidelines,
    protocols): staged and promoted into the practitioner's personal
    knowledge library via `core_store.create_staged_source()` +
    `_promote_staged_async(..., personal=True)`.

### Session handling and multi-turn continuity

If no `session_id` is given on `POST /api/me/consult`, a new consult
session is created (`vault.create_session`) immediately using the
instantaneous deterministic summary
(`reasoner.format_deterministic_consult_summary`), while any unsummarized
prior sessions and `_auto_draft_session_documents` are scheduled onto
`BackgroundTasks` so retrieval starts with zero pre-stream LLM blocking.
(Explicit `POST /api/me/clients/{id}/sessions/init` still generates the
LLM-authored opening briefing synchronously when starting a session from
the UI CTA.)

Multi-turn continuity is split cleanly by stage:
- **Retrieval & Checker** receive `raw_question` (the current turn's
  question only) plus a compact `recent_turns` snippet (last 3 Q&A pairs,
  answers truncated to 300 chars) passed into `form_search_query()` /
  `decompose_query()` solely to resolve follow-up pronouns ("her", "that
  dose", "what else?") into standalone search queries — keeping embeddings
  sharp and per-hop prompts compact.
- **Reasoner & Turbo** receive `reasoner_question`, which prefixes the
  full `initial_summary` (explicitly labeled as a session-start snapshot
  so live `Client context` takes precedence for labs or documents added
  mid-consultation), compacted 1-line summaries of older turns
  (`history[:-2]`), and the last 2 turns verbatim onto `raw_question` for
  full conversational prose continuity.

### The two retrieval modes

`body.retrieval_mode` selects one of three paths (turbo is covered
separately below). **`general_lookup` is the default** on both backend
and frontend (`ConsultRequest.retrieval_mode = "general_lookup"`);
**`deep_research`** is opt-in per question:

**`deep_research`** — two-stage graph traversal:

1. **Stage 1 — `two_stage_discover()`** (`app/retrieval/traversal.py`):
   a wide, per-document-capped seed (`seed_search.seed()` with
   `top_k=cfg.traversal_seed_top_k_broad`,
   `max_chunks_per_document=cfg.seed_max_chunks_per_document`, running its
   two vector queries and one fulltext query concurrently via
   `ThreadPoolExecutor(max_workers=3)`). When the merged seed pool exceeds
   `fusion.PREFILTER_KEEP` (25), `app/retrieval/fusion.py`'s cross-encoder
   + RRF pre-filter (see the `general_lookup` section below for the full
   mechanism) trims it before the per-document cap runs, so that cap
   drops each document's weakest matches by real fused relevance rather
   than raw vector/fulltext merge order. Followed by one structural 1-hop
   chunk expansion (`store.fetch_hop_neighbors`, up to
   `cfg.traversal_stage1_hop_limit` chunks), then **one unified batched
   relevance judgment** (`judge_fn`) over the combined unique seed + 1-hop
   Chunk pool, followed by a per-document diversity cap. Sets
   `SeedResult.seeds_judged = True` and records `visited_ids` +
   `pre_path_log` (`hop=0`) so Stage 2 starts directly at Hop 1 without
   re-judging Stage 1's frontier. Reported under the agent name `discover`.

2. **Stage 2 — `GraphTraversalRetriever.retrieve_streaming()`**: iterative
   hop-by-hop traversal starting from Stage 1's already-judged diverse
   frontier, budgeted for `cfg.traversal_stage2_max_depth` (default 2)
   additional hops. (Direct single-stage callers passing `seeds_judged=False`
   still run a `hop=0` seed judgment before Hop 1, falling back to the
   unfiltered seed set if every seed is judged irrelevant.)

   **Compact integer-index relevance judging (`RELEVANCE_SCHEMA`).**
   `llm_judge_relevance()` numbers candidates `[0]..[N-1]` in the prompt
   and asks `Role.ANSWER_ENGINE` (`max_tokens=2_048`, `NO_THINKING`) for
   `{"relevant_indices": [int, ...]}` — returning only the 0-based integer
   indices of relevant candidates (~10-20 output tokens instead of echoing
   dozens of full UUID strings, eliminating both output-token latency and
   UUID copy/mangling drops).

   **Indexed 2-step entity-bridged chunk hops (`store.fetch_hop_neighbors()`).**
   Frontier lookups use labeled `MATCH (n:Chunk|Entity {id: fid})`
   (`NodeUniqueIndexSeek`, ~4-15ms) and expand directly to unvisited
   `:Chunk` passages — both adjacent chunks (`NEXT_CHUNK`) and 2-step
   entity-bridged chunks `(n:Chunk)-[:MENTIONS]->(e:Entity)<-[:MENTIONS]-(neighbor:Chunk)`
   filtered to specific shared entities (`2 <= COUNT { (e)--() } <= 300`,
   ordered by ascending degree so rare clinical concepts bridge first and
   platform-wide mega-hubs like `inflammation` or `oestrogen` are skipped).
   Always returns real `:Chunk` passages rather than bare `:Entity` labels.

   Each hop: fetch unvisited
   neighbors of the current frontier (one Cypher call), batch them into
   one LLM relevance judgment against the original question + patient
   context + everything accumulated so far (not just the immediate
   parent — a candidate can be relevant because of something found three
   hops back), keep the relevant ones as the next hop's frontier. Stops
   when the frontier goes empty (`frontier_empty`, the primary/intended
   stop) or neighbors run out (`no_new_candidates`); `max_depth`
   (default 5, `cfg.traversal_max_depth`) is a circuit breaker, not the
   primary stopping logic. `retrieve_streaming()` yields a `HopStart`
   (`checking_labels` — the candidate titles about to be judged) right
   before each hop's relevance-judgment call, and a `HopProgress`
   (`kept_labels` alongside the existing counts) once it finishes —
   found live, 2026-12-01: a hop's judging call is a real 60-100s+
   round trip, and a bare "hop 3 of 5, judged 18 candidates" with no
   titles gave the practitioner nothing concrete to read while it ran.
   `app/main.py` reports both as `agent_progress` SSE events so the UI
   can show which sources are being checked, not just a count, instead
   of sitting silent for the 80-100s+ a broad question can legitimately
   take.

   Grade and a practitioner's own per-document weight
   (`vault.get_source_weights`, expanded along `(:Document)-[:CITES]->(:Document)`
   via `store.expand_citation_weights()` so crawled references inherit
   their citing document/expert's weight unless overridden) never *exclude*
   a candidate from seeding
   or traversal — they're a trust signal the Reasoner weighs when sources
   conflict, applied only as a final sort order on the accumulated
   context (`GraphTraversalRetriever.retrieve_streaming`'s `_trust()`).
   Folder/topic scoping (`store.in_scope`) and private-document access
   (`accessible_private_ids`) *are* hard filters, applied at every hop,
   not just the seed — re-checked each hop so a scoped-out or
   inaccessible document can't re-enter two hops deep.

   After stage 2 finishes, `_cap_chunks_per_document` in `main.py` caps
   how many chunks from any single document reach the Reasoner
   (`cfg.traversal_max_chunks_per_document_final`), applied over the
   already-trust-sorted list so it keeps each document's highest-trust
   chunks.

**`general_lookup`** (`app/retrieval/general_lookup.py`'s `lookup()`) —
one fast pgvector call, no graph traversal, no Neo4j round-trip. It
calls `seed_search.form_search_query()` first before embedding —
embedding the raw question directly previously returned completely
unrelated chunks for a short/vague question ("data for athletes")
because a 3-4 word query has too little to lock onto in embedding space.
It pays the same one cheap `Role.ANSWER_ENGINE` call deep_research's
seed stage already pays, then searches **three ways**: vector search on
`f"{patient.as_query_text()}\n\nQuestion: {search_query}"` (the formed
query) and on `f"{patient.as_query_text()}\n\nQuestion: {question}"` (the
practitioner's raw wording) — the two embeddings batched into a single
`Role.EMBEDDER.embed()` call — plus a Postgres full-text (`ts_rank`)
search on `search_query` via `pgvector_store.search_fulltext()`. All
three hit `pgvector_store`'s `chunk_embeddings` table, and all three
result sets are merged, deduped by chunk id, in that order. The two
vector searches exist because a single LLM-formed paraphrase can itself
drift from how the source material is actually worded — found live,
2026-11-30: real answers going missing despite the source genuinely
being in the library, with no second attempt from a different angle
before the pipeline gave up. The full-text search exists because a pure
embedding search can miss an exact term it doesn't lock onto precisely —
a drug name, a lab code, an acronym — found live, 2026-11-30,
researching recall gaps: unlike `seed_search.seed()` (deep_research's
seed stage, which already pairs vector search with Neo4j's fulltext
index), `general_lookup` had no keyword search at all. `search_fulltext()`
ranks on `text_fts`, a `GENERATED ALWAYS AS (to_tsvector('english',
text)) STORED` column with a GIN index (`pgvector_store.ensure_schema()`)
— generated once at write time, not re-tokenized per query, same "small
corpus, no ANN index yet" reasoning as the vector column. Costs one
extra string in the already-batched embed call, one extra (cheap,
no-ANN-index) pgvector vector query, and one GIN-indexed fulltext
query — no new LLM reasoning call.

**Split before searching, when the question is genuinely compound.**
`general_lookup.decompose_query(question, patient)` — one more
`Role.ANSWER_ENGINE` call, before `form_search_query()` runs at all —
judges whether the question is actually asking about more than one
distinct topic at once ("what does this cortisol pattern suggest, and
is the magnesium dose appropriate" is two topics, not one) and, if so,
splits it into 1-3 standalone sub-queries. The common case — an already
atomic question, which is most of them — returns exactly one sub-query
(the question itself), so the only added cost is the one decompose call;
no extra search fanout. A genuinely compound question gets each
sub-query run through the full pipeline independently (`_search_one()`
— the same form-query + dual-embed + three-way-search body `lookup()`
always ran, pulled out so each sub-query can run it), concurrently
across sub-queries, then every sub-query's candidates merge/dedup
before rerank/cap — same merge-by-id already used to combine the three
searches *within* one sub-query.

Built without a demonstrated recall gap — `recall_eval.py`'s 12 cases
are all single-topic and were already passing — on explicit instruction
to build it regardless of that. Falls back to `[question]` (searched
unsplit, same as before this feature existed) on any decomposition
failure, same "degrade gracefully, never fail the whole lookup over one
bad call" pattern `rerank()` and `generate_chunk_context()` both use.

The three searches run concurrently
(`ThreadPoolExecutor(max_workers=3)`, same pattern ingestion's per-passage
graph extraction already uses) — found live, 2026-11-30: they're fully
independent (two different embeddings, one keyword query, no data
dependency between them) but ran one after another, costing roughly 3x
one search's own latency (~40ms each against production, per
`pgvector_store.search()`'s own docstring) for no reason.

The merged result is then capped to `cfg.traversal_max_chunks_per_document_final`
chunks per document, **on the merge's own relevance order** (the rank
each of the three searches above already returned, preserved through
the dedup) — found live, 2026-11-30: with no cap here at all (deep_research
has one, general_lookup didn't), a real benchmark run returned 5 of 15
chunks from a single document, crowding out the cross-document coverage
a real answer often needs; this cap's own first version then capped
*after* sorting by grade, which found a live bug of its own — capping
by grade drops a document's least-*trusted* chunks, not its
least-*relevant* ones, since grade is a static per-document trust score
with no idea which of that document's chunks actually answers this
question. Fixed to cap on relevance order (same fix `seed_search.seed()`'s
own per-document cap already had right), then sort the capped result by
grade only for presentation — never before the cap. Each chunk's
cosine-similarity or `ts_rank` `score` is carried through onto the final
record (previously computed by `pgvector_store.search()` and silently
discarded).

**Cross-encoder + RRF pre-filter, before the LLM judge ever sees the
pool.** Built from a live benchmark against `recall_eval.py`'s cases on
production, 2026-12-02: `app/retrieval/fusion.py`'s
`cross_encoder_scores()` runs a local `cross-encoder/ms-marco-MiniLM-L-6-v2`
model (lazy-loaded, same "resident model via `transformers`" pattern as
`app/clients/local_embedder.py` — ~22M params, stays resident in the one
gunicorn worker once loaded) over every merged candidate against the
question directly (~1.3s on the production VPS's CPU for ~80
candidates). `rrf_fuse()` (reciprocal rank fusion, Cormack et al. 2009,
`k=60`) then combines the vector-search rank, the fulltext-search rank,
and this cross-encoder rank into one score per candidate, and only the
top `fusion.PREFILTER_KEEP` (25) survive to `rerank()` below — shrinking
that call's prompt and making it faster without changing what it
decides: this is a pre-filter only, it never makes the final keep-or-
drop call itself, and is skipped outright when the merged pool is
already <= 25. Wired into both this function (`_search_one()`) and
deep_research's Stage 1 (`seed_search.seed()`, see above). Verified live
afterward by re-running `recall_eval.py` against production with the
pre-filter forced off (`PREFILTER_KEEP` monkeypatched huge): identical
11/12 pass rate either way — the one failing case is a pre-existing gap
(the expected document's title no longer matches what the benchmark
case names), not something this pre-filter introduced.

**Reranked before that cap, not after.** `general_lookup.rerank()` — one
batched `Role.ANSWER_ENGINE` `chat_json` call (`RERANK_SCHEMA`,
`max_tokens=2_048`, `NO_THINKING`) numbering candidates `[0]..[N-1]` and
returning `{"relevant_indices": [int, ...]}` for passages that actually
help answer the question for this patient (the same compact integer-index
pattern `traversal.py`'s `llm_judge_relevance()` uses). Candidates judged
not relevant are dropped before the per-document cap runs, so a document's
cap-worth of slots is spent on passages actually judged relevant, not just
whichever ranked highest on raw similarity. If reranking drops every
candidate (or fails), `lookup()` falls back to the unfiltered pool rather
than emptying the result.

Skipped entirely — no LLM call at all — when there's at most one
candidate in the merged pool. Not a "pool is small enough" heuristic
(a vague question returning few, low-quality matches is exactly where
a bad match matters most, so skipping reranking broadly for small pools
would undermine the whole point of adding it) but a provably-safe
no-op: with <=1 candidate, the fallback-if-empty rule above means the
verdict could never change the outcome either way — judged relevant,
it's kept; judged irrelevant, the fallback keeps it anyway, since
dropping the only candidate would empty everything. Saves one LLM
round-trip on every narrow/single-match question for free.

It returns a `TraversalResult` shaped identically to the deep_research
path (`depth_reached=0, stopped_reason="general_lookup"`, empty
`path_log`) so every downstream consumer (Reasoner, Checker, the SSE
result builder) handles it with no special-casing.

**Recall regression check:** `scripts/recall_eval.py` is a standalone
script (not a pytest suite — needs a real Postgres with real
embeddings, which local dev's broken pgvector install doesn't have), a
small durable set of (question, expected real document) pairs run
against `general_lookup.lookup()`. Found live, 2026-11-30: every recall
fix above this point was verified by hand, one question at a time,
against production, with nothing to catch a future change quietly
reintroducing a recall gap. Run it with
`PYTHONPATH=. python scripts/recall_eval.py` against a real environment
(production, via the disposable-script-over-SSH pattern, or a staging
DB); exits 1 if any case's expected document never surfaces.

**`Role.ANSWER_ENGINE` model choice matters a lot here — hidden
chain-of-thought is a real trap.** Found live, 2026-12-01/02:
`zai-org/GLM-5.3-Flash` and `moonshotai/Kimi-K3` both run hidden
chain-of-thought by default on this Nebius account, and no `extra_body`
shape tried (`thinking.disabled`, `chat_template_kwargs.enable_thinking`,
top-level `enable_thinking`) turns it off — `general_lookup`'s full
pipeline cost 80s on GLM-5.3-Flash for what should be a handful of
fast, structured calls (decompose/form-query/rerank/hop-judge are all
`Role.ANSWER_ENGINE`). `RETRIEVAL_MODEL` (`Role.ANSWER_ENGINE`) is on
`Qwen/Qwen3-30B-A3B-Instruct-2507` (zero hidden reasoning, ~0.2-0.3s/call),
while `CHECKER_LLM_MODEL` (`Role.CHECKER`) is on
`deepseek-ai/DeepSeek-V4.1-Flash-1017` (3x faster and more accurate on
large multi-panel lab tables). `REASONER_MODEL` is on
`deepseek-ai/DeepSeek-V4-Pro-0813` for `deep_research`, while
`general_lookup` and session document drafting route to
`deepseek-ai/DeepSeek-V4.1-Flash-1017` with automatic HTTP 529 fallback
to `REASONER_MODEL`.

### The Reasoner

`app/reasoning/reasoner.py`'s `REASONER_SYSTEM` is the prompt behind
every consult answer (`answer()` / `answer_streaming()`, on
`Role.REASONER`, streamed via `answer_streaming` in the live consult
path). Key points as the prompt currently reads:

**Extended thinking is enabled for every Role.REASONER free-text call**
(`answer()`/`answer_streaming()`, `library_answer_streaming()`,
`generate_session_document()`, and `turbo.draft_answer_streaming()`) —
none of them pass `extra_body` to `chat_text`/`chat_text_stream` any
more. Found live, 2026-11-30, researching why answers sometimes read as
reciting evidence rather than reasoning about it: every one of these
calls used to pass `extra_body=_NO_THINKING`
(`{"thinking": {"type": "disabled"}}`), inherited from a Kimi-K3-era
cost decision (30-120s+ with no visible quality gain at the time,
2026-09-14). On the "anthropic" provider (`app/clients/anthropic_client.py`),
`Role.REASONER`'s `chat_text`/`chat_text_stream` already ignore whatever
`extra_body` a call site passes and leave thinking at Opus 5/Sonnet 5's
adaptive default — so the disable dict was only ever doing anything on
the Nebius side, where it unconditionally blocked a thinking-capable
`REASONER_MODEL` from reasoning at all, with no way to turn it back on
short of a code change at every call site. Removed from every Reasoner
free-text call for that reason; harmless either way today (Nebius's
default `REASONER_MODEL`, `Qwen/Qwen3-235B-A22B-Instruct-2507`, has no
thinking mode to enable in the first place — the Instruct, not Thinking,
checkpoint), but it now engages automatically the day `REASONER_MODEL`
points at a thinking-capable deployment, on either provider, with no
further code change — a Qwen3 thinking-capable deployment defaults to
thinking **on** unless explicitly disabled (found live, 2026-09-15).
Still used for every `Role.CHECKER` call in `reasoner.py`
(`summarize_session`, `generate_consult_intake_summary`'s LLM fallback)
and every structured-output (`chat_json`) call anywhere — those are
short, format-bound notes/extractions, not the citation-grounded answer
the original cost/latency tradeoff was about, and (on Anthropic)
`chat_json`'s forced `tool_choice` is structurally incompatible with
extended thinking regardless.

**Chain-of-thought is capped and streamed live, not silent.** Reasoner
free-text and document-drafting calls are capped at `max_tokens=8_192`
(and bounded by `_STREAM_MAX_SECONDS = 150.0` in
`LLMClient.chat_text_stream()`). `deep_research` leaves thinking enabled
on `DeepSeek-V4-Pro-0813`, while `general_lookup` and session document
drafting pass `NO_THINKING` + `reasoning_effort: "minimal"` and route to
`DeepSeek-V4.1-Flash-1017` (with automatic fallback to `DeepSeek-V4-Pro-0813`
on HTTP 529). `chat_text_stream()` (`app/clients/llm_client.py` and
`anthropic_client.py`) yields `("thinking", text)` alongside
`("delta", text)`/`("done", usage)` (on Anthropic, read off
`thinking_delta` blocks); `app/main.py`'s consult and library-chat SSE
routes forward it as `reasoning_delta`. The frontend renders it in a
dashed-border "Thinking (unverified, not the final answer)" panel until
real answer text starts — never persisted and never checker-verified.

- Speaks in first person as a colleague ("what you 'know'"), never
  describes itself as searching or querying a database.
- Must cite the chunk/entity behind every clinical point inline as
  `[1]`, `[2]`.
- **The anti-fabrication rule has been loosened to explicitly allow
  reasonable clinical inference**, matching the Checker's own standard
  (`llm_checker.CHECK_SYSTEM`) word for word in intent. The current text:
  a passage that's merely topic-adjacent still doesn't cover the
  question, but "you may draw a reasonable clinical inference from facts
  the context actually states — ordinary clinical reasoning connecting a
  stated fact to a conclusion (e.g. a passage gives a lab value and its
  reference range; noting what that combination indicates is reasoning
  from the context, not inventing one)." What's still forbidden: stating
  a new fact/value/finding no passage gives, combined or otherwise, or
  borrowing a premise from outside medical knowledge the context itself
  never supplies. The prompt states explicitly that this is "the line
  the Checker that re-verifies this answer afterward draws too" — i.e.
  this version was deliberately written to stop being *stricter* than the
  Checker, which it previously was (see `specs/v16/01` for the prior
  asymmetry this closed).
- If nothing in the context supports an answer, the entire response must
  be one short sentence saying so — no padding, no explaining what the
  context does cover instead.
- **Never lead with absence.** That one-sentence refusal is only for
  when there's genuinely nothing to reason from — the prompt now
  explicitly forbids opening an otherwise-substantive answer with "the
  context doesn't state X" before getting to what it does state. Found
  live, 2026-11-30, benchmarking the app's answer against plain Claude on
  the same question: the model opened with "Nothing in this library
  directly states a typical cause..." and only then gave a real,
  substantive synthesis — the refusal sentence smuggled in as a framing
  device for an answer that didn't need it. Caveats now belong after the
  substance, qualifying a real answer, never as the opening frame in
  place of one. `LIBRARY_CHAT_SYSTEM` (below) got the identical
  instruction.
- Multi-passage synthesis is explicitly allowed when passages "read
  together ... establish the answer or support a reasonable inference."
- Grade/trust: every source is eligible regardless of score; a lower-
  trust source isn't excluded, but a genuine disagreement between two
  sources should be resolved in favor of the higher-trust one, stated as
  such.
- No placeholder brackets standing in for real values; terse, no
  preamble/wrap-up; structured as a direct clinical answer followed by
  optional `## Confirm with client` / `## Next steps` sections (omitted
  entirely if empty, not left as headers with nothing under them).

### The Checker

`llm_checker.py`'s `check()` splits the answer into sentences
(`_sentences()`, splitting on newlines first so bulleted items aren't
merged into one run-on unit) and makes one batched `chat_json` call
judging every sentence against the **cited** evidence passages (filtering
`reasoned.citations` to `[N]` markers referenced in `reasoned.text`, or
all citations when no `[N]` markers exist such as Turbo mode, each
truncated to 2,000 chars) plus patient context (truncated to 12,000 chars)
at once.

`CHECK_SYSTEM` grounds a sentence if a single passage states it, if
combining facts across several passages establishes it, or if it's "a
reasonable clinical inference drawn directly from facts the evidence
actually states" — the same standard `REASONER_SYSTEM` now mirrors. It
fails a sentence closed (treats it as unsupported) if the model drops it
from the response, cites an out-of-range evidence index, or gives an
empty evidence list.

Each judgment also carries a `meta_commentary` flag — true for a
sentence that describes the evidence itself ("nothing in this library
addresses X," "these sources agree on every point," "this comes from a
single low-trust source") rather than stating a clinical fact. Those
pass regardless of `supporting_evidence_indices` (which is expected to
be empty for them) — a statement *about* the evidence can't be a
hallucinated clinical claim, so it shouldn't share a verdict bucket with
one. Found live, 2026-11-30, benchmarking the app's answer against plain
Claude on the same question: the Reasoner hedges in this style often,
especially over sparse library coverage, and every one of those hedges
was being flagged "unsupported" right alongside any real hallucinated
claim — same risk bucket for two very different things. A response that
omits the flag (an older cached response, a model ignoring the schema
hint) defaults to non-meta and still fails closed.

In the normal (non-turbo) flow (`main.py`'s `me_consult` stream): if the
verdict is `"weak"` (any unsupported sentences), there is **one bounded
surgical revision** — `reasoner.revise_unsupported_fast()` runs on
`Role.CHECKER` (`NO_THINKING`, `max_tokens=4_096`) to ground or remove
*only* the flagged sentences while keeping every already-supported
sentence verbatim (rather than re-running a full `Role.REASONER`
chain-of-thought pass from scratch), followed by `llm_checker.check()` on
the revision. If the revision produces a `"pass"` or strictly fewer
unsupported sentences, the revised text/verdict replace the original.
Whatever is still unsupported after that (or if the surgical revision
raises) is **stripped** from the final answer text via
`_strip_unsupported()`. The unsupported claim never ships in the answer
alongside a warning; it's cut.

### Turbo mode

`app/reasoning/turbo.py` is an opt-in (`practitioners.turbo_mode_enabled`,
toggled on the Profile page, enforced server-side as described above)
that **inverts the whole order**. Every other mode retrieves first, then
grounds the answer in what was retrieved. Turbo mode:

1. `turbo.list_accessible_titles()` — document **titles only**, no
   content, no embeddings, filtered by the same private-document-access
   and folder/topic scoping every other path uses, deliberately **not**
   grade-filtered (grade is a trust signal everywhere else, never a gate;
   a bare title has no content to gate in the first place — this was a
   bug found live and fixed, since this function used to call
   `store.catalogue(min_grade)` which actually excludes by grade, unlike
   every other retrieval path).
2. `turbo.draft_answer_streaming()` — `Role.REASONER`, `TURBO_DRAFT_SYSTEM`,
   given only those titles as light context ("you have NOT read these
   documents"). The draft is explicitly forbidden from using `[1]`/`[2]`
   citation markers at all, since nothing has been retrieved yet — any
   such marker "would be fabricated by construction." This is ordinary,
   unconstrained LLM inference from general clinical knowledge.
3. **Then** a real verification search runs: `general_lookup.lookup()`
   using the draft text itself as the query (general_lookup is the right
   tool here — one fast pgvector call, no query-forming round-trip
   needed since there's already text to search with).
4. If that search found anything, `llm_checker.check()` is called —
   **completely unmodified**, the exact same function every other mode
   uses — by constructing a `reasoner.ReasonedAnswer(text=draft_text,
   usage=draft_usage, citations=traversal.accumulated)` from the draft
   plus the fresh verification evidence. The Checker has no idea it's
   checking a turbo draft instead of a normally-generated answer; it just
   sees a `ReasonedAnswer` and citations, same as always.
5. **Critically, `_strip_unsupported` is never called on a turbo
   answer.** Confirmed with the user and stated explicitly in the code:
   turbo's whole point is a fast answer that may go beyond the library,
   and verification exists to *disclose* what is/isn't confirmed, not to
   cut the answer down to only what matches. `verdict["unsupported"]`
   ships as-is in the `result` event's `"check"` field for the frontend
   to render as a disclosure list, while the answer text itself stays
   whole. If the verification search found nothing at all, a synthetic
   `"weak"` verdict with an explanatory note is attached instead of
   running the Checker on empty evidence.

### Shadow-mode agentic retrieval (not live)

`app/retrieval/agentic.py` plus `app/reasoning/citation_gate.py` are an
evaluated alternative architecture — **not wired into
`/api/me/consult`'s default path**, and the module docstring says so
explicitly. Instead of the fixed query-rewrite → seed → judged-hop
pipeline above, the model gets real tools (`search`, `get_document`,
`find_similar`, `submit_answer`) and decides turn by turn whether it has
enough evidence, via `get_client(Role.ANSWER_ENGINE).chat_agentic(...)`
(a two-tier design: the search/decide loop runs on the cheap
`ANSWER_ENGINE` tier, only the final answer write pays for `Role.REASONER`
— found live that running every turn on the expensive tier made the loop
slower than the pipeline it was meant to replace).

`citation_gate.check_grounding()` is the mandatory verification specific
to this architecture: because the agent's own `submit_answer` already
declares exactly which chunk backs which claim (`{"chunk_id",
"supports"}`), the gate just judges whether each cited chunk actually,
specifically supports its claimed sentence — a different and cheaper
check than `llm_checker.check()`'s sentence-splitting approach, since the
evidence set here is exactly the cited chunks, nothing else. A citation
whose `chunk_id` was never actually seen in the trace fails closed
without spending a judgment call.

The only live entry point for this path is `scripts/shadow_eval_agentic.py`
(and `tests/test_agentic_retrieval.py`). The existing two-stage
graph-traversal pipeline stays the production default "until a real
shadow-mode eval shows this path matches or beats it" — per the
module's own docstring. Treat this as evaluated, not production.

## "Ask the Library"

`app/main.py`'s `me_library_chat` (`POST /api/me/library-chat`, with
`GET /api/me/library-chat` listing history) is a separate, client-less
surface reachable globally from the Rail (every practitioner page), not
just from a client's consult view. It deliberately runs the *same*
retrieval pipeline (`general_lookup.lookup()` or
`two_stage_discover()`/`GraphTraversalRetriever` depending on
`retrieval_mode`) against a neutral `PatientContext` —
`_neutral_patient_context()` returns one with `name="General inquiry (no
client)"` and everything else empty, so every "none recorded" branch
already built into the pipeline just does the right thing with no new
code.

It has its **own answer prompt**, split out deliberately:
`reasoner.LIBRARY_CHAT_SYSTEM` / `library_answer_streaming()` — **not**
the consult `REASONER_SYSTEM`. This split happened because reusing the
consult prompt produced `## Confirm with client` / `## Next steps`
section headers and client-consultation framing in a flow with no client
at all. `LIBRARY_CHAT_SYSTEM` answers as a plain research assistant over
the library: full explanatory prose, natural structure, no artificial
terseness, no fixed consultation sections — same citation/anti-
fabrication discipline (cite everything, no filling gaps from general
knowledge), just without the consult-flavored output shape.

Found live, 2026-11-30, benchmarking this exact path's answer against
plain Claude on the same question: `LIBRARY_CHAT_SYSTEM` had never
gotten the "reasonable clinical inference" loosening `REASONER_SYSTEM`
got — it still said to refuse "rather than constructing an answer by
inference," a stricter standard than the consult path for the same
underlying retrieval, likely the larger contributor to that benchmark's
thin answer. Now mirrors `REASONER_SYSTEM`: allows ordinary inference
from stated facts, still forbids inventing a new fact, and (same fix as
`REASONER_SYSTEM`) no longer leads an otherwise-substantive answer with
a sentence about what the evidence doesn't cover.

The Checker call here passes `""` as `patient_context_text` (not
`patient.as_query_text()`) — passing the neutral patient's "Client:
General inquiry... none recorded..." boilerplate used to be fed to the
Checker as if it were real evidence, for a flow with no client at all;
that's fixed.

History **is persisted** (`core_store.library_chat_turns`,
`add_library_chat_turn`/`list_library_chat_turns`), keyed to the
practitioner only, never a client — an explicit product decision
overriding an initial "ephemeral" recommendation. The last 6 turns are
folded into the question text the same multi-turn-continuity way consult
does.

Frontend: `web/src/lib/stores/askLibrary.svelte.ts` is a single
module-level store (not per-component state), deliberately shared so the
dashboard's compact preview card and the global Rail button drive the
*same* conversation rather than two independent ones.
`AskLibraryModal.svelte` is mounted once at the practitioner layout
level so it survives navigation; `AskLibraryPanel.svelte` is the compact
dashboard card. `streamLibraryChat()` (`$lib/libraryChatStream`) consumes
the same SSE event shape (`agent_start`/`agent_progress`/`agent_done`/
`answer_delta`/`result`/`error`) the consult stream uses.

**That same module-level sharing leaked across accounts until
2026-12-02.** Being module-level state (deliberately, for the reason
above) also meant it survived a logout — `Rail.svelte`'s logout only
does a client-side `goto()`, never a full page reload, so `turns`/
`loadedHistory` stayed in memory into the next session. Found live: a
superadmin logged out and into a different admin account and still
saw the first account's history. The backend was never the problem
(`GET /api/me/library-chat` already filters strictly by
`session["id"]`) — purely a client-side leak. Fixed with
`askLibrary.reset()` (clears `turns`, `loadedHistory`, and the rest of
the in-flight state), called from `Rail.svelte`'s logout handler
before navigating away.

## Citation rendering

The Reasoner/library-chat text contains raw `[1]`, `[2]`, or grouped
`[1, 3]` markers. Two different renderers turn these into something
clickable, for two different destinations:

- **Live chat** — `web/src/lib/markdown.ts`'s `renderAnswerHtml(text,
  sourceTitles)`: parses Markdown with `marked`, sanitizes with
  DOMPurify, then replaces each citation group (`CITE_GROUP` regex,
  matching one-or-more comma-separated numbers inside brackets, since the
  Reasoner sometimes groups several citations into one bracket instead of
  writing one bracket each) with a `<sup><button class="cite"
  data-cite="N" title="...">N</button></sup>` chip showing just the
  citation number, with the source's full title as a hover tooltip
  (`title=`) — found live, 2026-12-02: an earlier version showed the
  title truncated to 10 chars inline, which read as clutter breaking
  the sentence's flow; the full title is still one hover away, same as
  a footnote number in print. This happens *after* sanitizing
  specifically so DOMPurify never needs to be told to allow
  button/data-* attributes on arbitrary LLM-generated markdown.
  Clicking the chip (handled by the surrounding Svelte component's
  `onAnswerClick`, keyed on `data-cite`) looks up the matching entry in
  the turn's `sources` array (built server-side in `main.py` from
  `traversal.accumulated`, filtered to only the labels the answer
  actually cited — not everything retrieved); for a chunk-kind source
  with a `document_id` it opens the source passage directly
  (`openInLibrary()` / a new tab to `/practitioner/knowledge/
  {document_id}?locator=...`) — found live, 2026-12-02: the previous
  behavior only scrolled to a `<details class="sources-acc">` sources
  accordion that sits **collapsed by default**, so in practice the
  click visibly did nothing. An entity-kind source (no single backing
  document) still falls back to expanding that accordion and
  scrolling. `AskLibraryModal.svelte` had no click handler on citations
  at all before this fix; it now has the same `onAnswerClick`.
- **Saved documents** (Consult Draft Editor) —
  `resolveCitationsForDocument(text, sources)`: a different renderer for
  a different medium. A saved document is persisted as plain HTML
  (`session_documents.content`), not re-rendered from Markdown + a live
  sources array on every view, so citations are *baked in* at save time
  as `<sup class="cite" data-locator="..." data-doc-id="...">N</sup>` —
  a bare numbered superscript in reading order (first appearance = 1),
  with a `<div class="references"><ol>...` list of full titles appended
  at the end — the citation-heavy style a finalized clinical
  document/PDF wants, versus the chat thread's inline title chips. See
  `specs/client-record.md` for where this is actually used.

`main.py`'s `result` event (and the library-chat equivalent) also
reports `"searched"` — every document the pipeline retrieved and kept,
deduped by document, regardless of whether the final answer cited it —
answering "what did it even look at," a distinct question from
"sources," which only lists what's actually cited.

## Clinical patterns (`app/clinical_patterns.py`)

A pooled, de-identified library of clinical findings-to-recommendations
extracted from every practitioner's *finalized* consult documents
(`extract_and_save_patterns`, called from the document-save path, best-
effort). Extraction always routes to Claude directly regardless of the
live provider toggle — this is flagged in the code as one of the few
places where getting the provider choice wrong has real consequences
(de-identification correctness), unlike most of the pipeline which
follows a superadmin's general model preference.

`relevant_patterns_text(question)` is injected into the Reasoner's prompt
(and the document-drafting prompt) as background context only, in its
own clearly-labeled block ("Patterns observed across other (unrelated,
de-identified) consultations... never a substitute for this client's own
findings"). It is never a fact source about any specific client — the
Reasoner/Checker prompts don't treat it as citable evidence the way a
real knowledge-base chunk is.

## Technical Specs

- **Entry points**: `POST /api/me/consult` (`app/main.py`'s `me_consult`,
  SSE stream) and the "Ask the Library" library-chat equivalent — see
  `specs/api-specs.md` for the full request/response/SSE-event shape;
  this file covers the pipeline behind them, not the wire contract.
- **Retrieval paths**: `app/retrieval/general_lookup.py` (`lookup()` —
  decompose → form-query → dual-embed → three-way pgvector search →
  cross-encoder+RRF pre-filter → rerank → per-document cap) and
  `app/retrieval/traversal.py` (`GraphTraversalRetriever.retrieve_streaming()`
  — seed via `app/retrieval/seed_search.py`'s `seed()`/`two_stage_discover()`
  (same cross-encoder+RRF pre-filter before its per-document cap), judge
  the seed frontier, then hop-judge-prune to `max_depth`). Both return a
  `TraversalResult` (`accumulated`, `path_log`, `usage`) so `app/main.py`
  and `app/reasoning/reasoner.py` branch on neither.
- **Candidate fusion**: `app/retrieval/fusion.py` — `cross_encoder_scores()`
  (local `cross-encoder/ms-marco-MiniLM-L-6-v2`) and `rrf_fuse()`
  (reciprocal rank fusion), shared by both retrieval paths above.
  `PREFILTER_KEEP` (25) is the trim target.
- **Generation/verification**: `app/reasoning/reasoner.py`'s
  `answer_streaming()` (`Role.REASONER`, streamed) writes the cited
  answer; `app/reasoning/llm_checker.py`'s `check()` (`Role.CHECKER`)
  sentence-splits it and judges each sentence against `accumulated`,
  returning `{verdict, unsupported}`; `app/main.py` strips unsupported
  sentences for every mode except Turbo (kept, flagged, not stripped —
  see the Turbo mode section above).
- **Turbo mode**: `app/reasoning/turbo.py` (`list_accessible_titles()`,
  `draft_answer()`) — drafts from title-only context, then runs
  `general_lookup.lookup()` on the draft text itself as a post-hoc
  verification search, reusing `llm_checker.check()` unmodified.
- **Clients used**: `Role.ANSWER_ENGINE` (query forming, decomposition,
  reranking, per-hop judging), `Role.EMBEDDER` (all vector search),
  `Role.REASONER` (final answer / Turbo draft), `Role.CHECKER`
  (anti-hallucination judging) — see `app/clients/llm_client.py`'s
  `Role`/provider-routing table.

## Functional Requirements

- A practitioner picks a retrieval mode per question (`general_lookup`,
  `deep_research`, or `turbo` — the last gated on
  `practitioners.turbo_mode_enabled`); the mode choice doesn't change
  downstream result shape (`TraversalResult`), only how `accumulated`
  gets built.
- `general_lookup.lookup()` must search on both the LLM-formed query
  and the practitioner's raw wording, plus a fulltext pass, merged by
  id — a single phrasing must never be the only chance to find a chunk.
- A genuinely compound question must be split into standalone
  sub-queries (`decompose_query()`) before search; an atomic question
  (the common case) must incur no extra search cost beyond the one
  decompose call.
- Every retrieved candidate must be judged for actual relevance to the
  question (not just surface similarity) before being spent against a
  document's chunk budget — `general_lookup.rerank()` for the fast
  path, `llm_judge_relevance()` for every hop *and* the seed frontier
  in deep_research — except the provably-safe skip when there's at
  most one candidate (see the rerank section above for why that's safe).
- No single document may crowd out cross-document coverage:
  `traversal_max_chunks_per_document_final` (default 4) caps chunks per
  document in both retrieval paths, applied on relevance order, never
  on grade.
- Every sentence of a non-Turbo answer must be checker-verified against
  `accumulated` before reaching the practitioner; unsupported sentences
  are stripped. Turbo answers are never stripped — unsupported
  sentences ship with an explicit disclosure instead (the one place in
  the app unverified clinical text reaches the screen, and it must
  never be ambiguous that it is unverified).
- Citation rendering must never let the Reasoner's raw markdown reach
  the DOM unsanitized, and must distinguish "sources" (what the answer
  actually cited) from "searched" (everything retrieved).

## Non-Functional Requirements

- **Latency**: `general_lookup`'s three searches run concurrently
  (`ThreadPoolExecutor(max_workers=3)`), each ~40ms against the current
  ~16K-row `chunk_embeddings` table (no ANN index yet — still fine at
  this size, see the audit note above). The cross-encoder+RRF pre-filter
  (`app/retrieval/fusion.py`) adds ~1.3s on the production VPS's CPU when
  the merged pool exceeds 25 candidates, but shrinks the subsequent LLM
  judge's prompt in exchange — net effect validated by re-running
  `recall_eval.py` with and against it (see the `general_lookup` section
  above). `fetch_hop_neighbors()` (one
  per deep_research hop) runs ~4-7ms warm after the `NodeUniqueIndexSeek`
  fix (was ~200ms-1.1s via an unindexed `AllNodesScan` before it — see
  that section above). Every chat role call is bounded by a timeout in
  `app/clients/llm_client.py` — `_CHAT_TIMEOUT_SECONDS` (90s) for most
  roles, but `Role.ANSWER_ENGINE` (every retrieval-phase call:
  decompose, form_search_query, rerank, per-hop judging) uses
  `_FAST_TIMEOUT_SECONDS` (20s) with one automatic retry instead —
  found live, 2026-12-02: Nebius's shared endpoint has real tail
  latency (6.6s vs 99s measured on an otherwise-identical call), and at
  the full 90s budget one unlucky draw in a chain of several sequential
  retrieval calls could single-handedly dominate a whole request (a
  reported 2.5-minute Ask-the-Library answer, almost all of it
  retrieval).
- **Circuit breakers**: deep_research stops at `traversal_max_depth`
  (default 5 hops, single-stage) or `traversal_stage2_max_depth`
  (default 2, two-stage discovery's stage 2) regardless of whether the
  frontier is still live — a correctness/cost backstop, not the primary
  stopping logic (`frontier_empty`/`no_new_candidates` are).
- **Graceful degradation, never a failed consult over one bad call**:
  `rerank()`, `decompose_query()`, `form_search_query()`, seed-frontier/
  per-hop relevance judging (`llm_judge_relevance()`), and
  `generate_chunk_context()` (ingestion-side, see `specs/ingestion.md`)
  all fall back to their pre-feature behavior on any LLM failure
  (timeout, malformed response) rather than raising — a degraded answer
  beats no answer. Found live, 2026-12-02: `rerank()`,
  `form_search_query()`, and `llm_judge_relevance()` had docstrings
  already claiming this, but no actual `try/except` backed it up for a
  raised exception (as opposed to a malformed-but-present response) —
  a timeout crashed the whole lookup instead of degrading. All three
  now genuinely do.
- **Fan-out bounds**: query decomposition is capped at 3 sub-queries;
  deep_research's per-hop candidate fetch is capped at
  `traversal_max_candidates_per_hop` (default 5) — both deliberate
  ceilings on worst-case cost per consult, not tuned against a measured
  limit.
- **Privacy/security**: `accessible_private_ids` and folder/topic
  scoping are hard filters re-applied at every hop and every search
  call (not just the seed) — a private or out-of-scope source must
  never re-enter via a neighbor edge or a later search. Grade is
  explicitly never a hard filter (a trust signal only), so it carries
  no access-control weight — don't rely on it for privacy.
- **Resource footprint**: the cross-encoder pre-filter's model
  (`app/retrieval/fusion.py`) is a second resident local model in the
  one gunicorn worker process, same size class (~22M params) as
  `app/clients/local_embedder.py`'s embedder fallback — but unconditional
  (loads lazily on first real retrieval call, then always stays
  resident) rather than only under `EMBEDDER_FORCE_LOCAL`. See
  `DEPLOY.md`'s `MemoryMax` history for the precedent this follows; small
  relative to the 6G headroom raised there, not a repeat of that
  incident.
- **Observability**: `retrieve_streaming()` yields a `HopProgress` after
  every hop and `main.py` emits `agent_start`/`agent_done` SSE events
  per AI-team call with real token usage and wall-clock duration — a
  broad deep_research question can legitimately take 80-100s+, and the
  stream must never go silent during that.

## Data Model

- **Postgres `chunk_embeddings`** (`app/retrieval/pgvector_store.py`):
  `chunk_id TEXT PRIMARY KEY`, `document_id TEXT`, `document_title TEXT`,
  `grade INTEGER`, `text TEXT`, `page_start/page_end INTEGER`,
  `embedding vector(cfg.embedding_dimensions)`, `is_private BOOLEAN`,
  plus a generated `text_fts tsvector` column (GIN-indexed) for
  fulltext search. No ANN index on `embedding` — exact cosine-distance
  sequential scan, ~16K rows, ~40ms (see the audit note above).
- **Neo4j** (`app/graph/schema.py`/`store.py`): `Document`, `Chunk`,
  `Entity` nodes, each with a `UNIQUE` constraint on `.id`;
  `(Document)-[:HAS_CHUNK]->(Chunk)`, `(Chunk)-[:NEXT_CHUNK]->(Chunk)`,
  `(Chunk)-[:MENTIONS]->(Entity)`, plus typed entity-entity
  relationships the KG-builder produces. `fetch_hop_neighbors()` relies
  on the frontier always being `Chunk` or `Entity` — see that section's
  index-fix note above for why the match pattern must stay labeled.
- **In-memory only** (not persisted): `TraversalResult`, `HopLogEntry`/
  `HopProgress`, `SeedResult` — all dataclasses that live for the
  duration of one consult request and are never written to a table.
- **HippoRAG 2 Personalized PageRank (`app/retrieval/ppr.py`, added 2026-12-03)**:
  `two_stage_discover()` and `GraphTraversalRetriever.retrieve_streaming()`
  rank degree-bounded (`2 <= deg(e) <= 300`) `Chunk <-> Entity <-> Chunk`
  and `NEXT_CHUNK` neighbors via pure-Python sparse power-iteration PPR
  (`store.fetch_ppr_subgraph()` -> `ppr.rank_ppr_candidates()`), falling back
  to `store.fetch_hop_neighbors()` when empty.
- **Fuzzy Search & Source-Listing Routing (`pgvector_store.py`, `store.py`,
  `reasoner.py`, added 2026-12-03)**:
  Both `general_lookup` and `deep_research` (`seed_search.seed()`) run
  `search_titles()` with `is_source_listing_query()` detection, multi-token
  scoring, and `rerank()` pinning; Postgres `search_fulltext()` includes
  `_or_prefix_tsquery()` fallback; Neo4j `seed_chunks_by_fulltext()` and
  `seed_entities_by_fulltext()` use `_fuzzy_lucene_query()` (`~1` / `*` with
  reserved `AND`/`OR`/`NOT`/`TO` excluded).

## Open items / things to double-check in the final assembly pass

- `app/main.py` is ~5000 lines; I read the full `me_consult` and
  `me_library_chat` bodies plus the ingestion routes near the top, but
  did not exhaustively read every other route in the file. If another
  domain file references a `main.py` route I haven't quoted, re-verify
  against the file directly rather than trusting a paraphrase from
  memory.
- `specs/v16/01-retrieval-recall-and-answer-availability.md` documents
  the Reasoner-vs-Checker asymmetry as "OPEN DECISION" at the time it was
  written. The current `REASONER_SYSTEM` text I read already contains
  the loosened inference language and explicitly says it matches the
  Checker's standard — so this decision has clearly been *resolved* in
  the direction of loosening the Reasoner, not the Checker. Worth
  confirming no later spec snapshot describes a different resolution
  (e.g. tightening the Checker instead) before treating this as settled.
- I did not find a `scripts/shadow_eval_agentic.py` run log or recent
  eval results in the repo to confirm agentic retrieval's current
  standing (still shadow, no decision yet) beyond what the module
  docstrings themselves say — that's consistent across both files I
  read, so I'm confident in the "not live" framing, but if a newer spec
  snapshot claims it graduated to production, the code (no call site in
  `main.py`) contradicts that.
