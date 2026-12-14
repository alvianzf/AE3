# Architecture

Functional Health Collaborative (production: https://functionalhealthcollab.com)
is a clinical-consult app built on a SvelteKit frontend and a FastAPI backend,
deployed as a single process on one VPS. For operational detail (TLS, NGINX,
systemd, the deploy pipeline, zero-downtime reload) see `DEPLOY.md` at the repo
root — this doc only covers the shape of the system, not how to run it.

`PLAN.md` at the repo root is the original Phase-1 POC plan (pre-SvelteKit,
all-Anthropic-with-Ollama-embeddings design). It is historical and superseded
by everything below — kept for context on where the project started, being
moved into a new `docs/` folder. Nothing in the current architecture uses
Ollama; embeddings are served by Nebius (or a local CPU fallback — see
"LLM provider and model routing" below).

## The three portals

Three SvelteKit route groups, each gated by its own `require_*` dependency in
`app/auth.py`:

- `web/src/routes/(public)/` — marketing site, practitioner directory,
  signup/login, contact form. No auth required.
- `web/src/routes/(practitioner)/` — a practitioner's consult workspace,
  client/vault management, library (read access), profile, billing.
- `web/src/routes/(admin)/` — the Library Studio, user/practitioner/client
  management, settings, audit log (see `specs/admin-portal.md`).

**There is no client-facing portal.** A `(client)/` route group and its
backend routes (`/api/me/entries`, `/api/me/questionnaire`, `/api/me/files`,
`app/wearables.py`) existed earlier in the project's history but were removed
deliberately in commit `671aae7` ("Remove client-portal access entirely").
Today a client's only interaction with the app is a one-time, no-login
`/intake/[token]` link (`web/src/routes/intake/`) — they fill in an intake
form once and never log in again. Finalized Client Reports are delivered to
clients manually, by email, outside the app (the consult document pane has a
"Copy for email" button for this). Any old spec describing a client portal,
client login, or `/client/*` routes is describing a state the code no longer
has.

## Data stores

Three different stores, each earning its place for a different reason:

### Postgres — `app/db.py`, `app/core_store.py`, `app/vault.py`

One physical Postgres database, split by Postgres **schema**, not by
database or by a tenant-id column:

- `public` schema (`core_store.py`) — cross-tenant data every portal needs
  regardless of practitioner: `admins`, `practitioners` (plan, approval
  status, profile fields), `client_directory`/`intake_link_directory`
  (routing pointers only — see `specs/auth-and-accounts.md`), `questionnaires`,
  `audit_events`, `app_settings`, `document_access`.
- `vault_<practitioner_id>` schema per Pro practitioner (`vault.py`) — that
  practitioner's clients, consult turns, lab/condition/medication records.

This is a direct schema-per-practitioner port of what used to be
one-SQLite-file-per-practitioner (`specs/v6`), kept deliberately rather than
collapsed into shared tables with a `practitioner_id` column, because the
isolation property of separate files was a *stated security requirement*
(`specs/v1/07-security.md` documents a real cross-practitioner data leak that
the one-file-per-practitioner design was there to prevent). A query that
doesn't explicitly `SET search_path` to another practitioner's schema cannot
see their rows — enforced by Postgres itself, not by application-level
filtering that a missing `WHERE` clause could silently defeat. `app/db.py`'s
`vault_connection()` sets `search_path` to the caller's own schema plus
`public`; there's no code path that sets it to two vault schemas at once.

### Neo4j — `app/graph/store.py`

The knowledge-library graph: `(:Document)-[:HAS_CHUNK]->(:Chunk)`, with
`(:Chunk)-[:MENTIONS]->(:Entity)` and typed `(:Entity)-[...]->(:Entity)`
clinical relationships extracted at ingest time. This is the substrate for
the "deep research" retrieval path — multi-hop graph traversal with
per-hop LLM-judged relevance pruning (`app/retrieval/traversal.py`,
`specs/v5`), and for the admin Library's Graph view (document/folder graph
and concept graph, `specs/v6.13`).

### pgvector — `app/retrieval/pgvector_store.py`

A `chunk_embeddings` table (via Postgres's `vector` extension) that
**duplicates** every chunk Neo4j already has — same chunk id, text,
embedding, grade, document title — written at ingest time right after the
Neo4j write (`app/main.py`'s `_ingest_pages`), not derived from Neo4j at
query time. This exists *alongside* the Neo4j traversal path, not instead of
it: a practitioner picks per-question which retrieval mode they want
(`retrieval_mode` on a consult turn). pgvector backs the fast "general
lookup" path — one vector-similarity query, no graph traversal, no Neo4j
round-trip — while Neo4j backs multi-hop "deep research." The duplication is
the point: it lets the fast path skip Neo4j entirely rather than adding
latency by querying it with a shortcut.

## LLM provider and model routing — `app/clients/llm_client.py`

Every AI-team role is a thin OpenAI-compatible client, resolved independently
by `Role` (an enum: `READER`, `GRAPH_BUILDER`, `EMBEDDER`, `ANSWER_ENGINE`,
`REASONER`, `CHECKER`). No business logic outside `clients/` ever constructs
a client or knows a base URL — a role's base_url/model/api_key come from
`app/config.py`, independently overridable per role via `<ROLE>_BASE_URL` /
`<ROLE>_API_KEY` env vars.

Two provider paths a role's client can resolve to:

- **Nebius** (OpenAI-compatible token-factory endpoint) — the default for
  every role, `LLMClient` in this file.
- **Anthropic** — `AnthropicLLMClient`, used only when the superadmin flips
  the live provider toggle (`/api/superadmin/llm-provider`,
  `core_store.get_setting("llm_provider", "nebius")`). This is a runtime
  setting, not an env var, specifically so it can be flipped without a
  redeploy.

When the provider is Anthropic, each of the five chat-capable roles maps to
a specific model, chosen by how much the role's output quality matters
versus how often it runs:

| Role | Anthropic model | Why |
|---|---|---|
| `REASONER` | `claude-opus-5` | The final, user-facing answer — quality matters most, it's the one thing the practitioner actually reads. |
| `CHECKER` | `claude-sonnet-5` | LLM-as-judge anti-hallucination check — needs real judgment, but runs once per answer (batched), not per passage. |
| `READER` | `claude-sonnet-5` | Per-source summary/grade at ingest — same quality-sensitive, low-volume reasoning as Checker. |
| `GRAPH_BUILDER` | `claude-haiku-4-5` | Per-passage extraction, fanned out across many passages per ingest — speed/cost matters more than peak quality. |
| `ANSWER_ENGINE` | `claude-haiku-4-5` | Per-hop relevance judging during traversal, also fanned out — same reasoning as Graph-builder. |

**`EMBEDDER` always stays on Nebius, regardless of the provider toggle** —
Anthropic has no embeddings API at all, so there's nothing for it to map to
in `_ANTHROPIC_MODELS`. `get_client()` special-cases this: Embedder's
provider lookup is hardcoded to `"nebius"` rather than going through
`get_provider()`.

A separate, emergency-only override sits below the toggle:
`EMBEDDER_FORCE_LOCAL` (`cfg.embedder_force_local`) swaps Embedder to a
CPU-local model (`app/clients/local_embedder.py`) with no billing dependency
at all, added after Nebius's account ran out of budget mid-demo and blocked
every consult at the seed-search embedding step. Using it for real requires
rebuilding the vector index and every stored chunk embedding at the local
model's dimension — it's a hotfix runbook step, not a normal boot-time
config choice.

A second, unrelated local model runs unconditionally rather than as a
fallback: `app/retrieval/fusion.py`'s cross-encoder pre-filter (see
`specs/retrieval-and-consult.md`), `cross-encoder/ms-marco-MiniLM-L-6-v2`.
In production, both `fusion.py` and `local_embedder.py` route inference
to the Rust ONNX sidecar (`rust/onnx-svc/`, `clinic-onnx.service` on
`127.0.0.1:8003` via `ONNX_SERVICE_URL`), keeping `torch`/`transformers`
out of the Python web and worker processes (falling back to lazy local
`torch` only when `ONNX_SERVICE_URL` is unset or unreachable).

`/api/health` pings every chat-model role plus Neo4j and Postgres
concurrently (`ThreadPoolExecutor`) and reports each independently, so a
single role's bad API key shows up as that role being down rather than a
coarse "nebius: ok/degraded" that could hide it.

## Technical Specs

- **Process shape**:
  - In local dev/tests (`CLINIC_WORKER_URL` unset), one FastAPI process
    (`app/main.py`) runs both HTTP serving and background workers.
  - In production (see `DEPLOY.md`), workloads are split across four
    single-VPS systemd units:
    1. `clinic.service` (`app/main.py`, 1 async Uvicorn worker, `MemoryMax=2G`) —
       API, SSE Consult streaming, and built SvelteKit static assets.
    2. `clinic-worker.service` (`app/worker.py`, `127.0.0.1:8001`, `MemoryMax=3G`) —
       background `ingestion_queue` and `link_crawler` workers.
    3. `clinic-crawler.service` (`cmd/crawler/main.go`, `127.0.0.1:8002`, `MemoryMax=256M`) —
       Go reference-link HTTP/HTML/PDF streaming fetcher.
    4. `clinic-onnx.service` (`rust/onnx-svc/`, `127.0.0.1:8003`, `MemoryMax=512M`) —
       Rust ONNX Runtime inference sidecar (`/rerank`, `/embed`).
- **Request-time connections**: `app/db.py` opens a Postgres connection
  per call via `core_connection()`/`vault_connection()` (the latter also
  setting `search_path`) — no persistent pool object tracked in this
  codebase. `app/graph/driver.py` holds a single module-level Neo4j
  driver, reused across requests (the driver's own internal connection
  pooling applies; not configured beyond the driver default here).
- **LLM role routing**: every AI-team call goes through `app/clients/
  llm_client.py`'s `get_client(role)` — see "LLM provider and model
  routing" above for the full role table. `app/config.py` is the single
  source for every base_url/model/api_key, independently overridable per
  role via `<ROLE>_BASE_URL`/`<ROLE>_API_KEY` env vars; no call site
  outside `clients/` ever constructs a client directly.
- **Health/observability**: `GET /api/health` (`app/main.py`) pings all
  6 chat-model roles plus Neo4j and Postgres concurrently
  (`ThreadPoolExecutor(max_workers=len(jobs)+2)`), each reported
  independently with its own `ok`/`ping_ms`/`error`, rather than one
  aggregated provider status — a single role's bad API key is visible
  as that role failing, not folded into a coarse "nebius: ok/degraded."
  Also reports process RSS (normalized to bytes regardless of host OS —
  `ru_maxrss` is KB on Linux, bytes on macOS/BSD).

## Functional Requirements

- The system must serve three structurally separate portals (public,
  practitioner, admin), each gated by its own `require_*` dependency in
  `app/auth.py` — no route is reachable without passing the gate its
  portal requires.
- There must be no client-facing authenticated portal: a client's only
  access path is a one-time, no-login `/intake/[token]` link: see
  [api-specs.md](api-specs.md)'s Client/Intake section for that route's
  wire shape.
- A practitioner must be able to choose, per question, between the
  pgvector-backed fast lookup and the Neo4j multi-hop traversal
  (`retrieval_mode` on a consult turn) — see
  [retrieval-and-consult.md](retrieval-and-consult.md).
- `Role.EMBEDDER` must never route through the Anthropic provider path,
  regardless of the live provider toggle — Anthropic has no embeddings
  API, so `get_client()` hardcodes Embedder's provider lookup to
  `"nebius"` rather than consulting `get_provider()`.
- `EMBEDDER_FORCE_LOCAL` must be available as an emergency, no-billing-
  dependency fallback (`app/clients/local_embedder.py`, CPU-local) —
  added live after a Nebius budget exhaustion blocked every consult at
  the seed-search embedding step. Using it for real requires rebuilding
  the vector index and every stored chunk embedding at the local model's
  dimension; it is a hotfix runbook step, not a boot-time default.
- `/api/health` must report every chat-model role, Neo4j, and Postgres
  independently, never as one aggregated status.

## Non-Functional Requirements

- **Latency**: `/api/health` probes all 8 dependencies (6 chat roles +
  Neo4j + Postgres) concurrently rather than sequentially — found live,
  run sequentially this endpoint took 2+s, almost entirely one-at-a-time
  chat-model round-trips; concurrent, it's bounded by the slowest single
  probe instead of their sum.
- **LLM call timeout & retry control**: both `LLMClient` (`app/clients/
  llm_client.py`) and `AnthropicLLMClient` (`app/clients/
  anthropic_client.py`) instantiate their underlying SDKs with the SDK's
  default retry behavior — `max_retries=0` is scoped to `chat_json()`'s
  own `with_options(...)` call only, on both providers, not the client
  constructor. Found live, 2026-12-02: setting it at the constructor
  also silently disabled the SDK's retry for `chat_text`/
  `chat_text_stream`, which have no retry loop of their own and depend
  on it — the Reasoner's one-shot streaming answer then failed outright
  on a transient blip instead of the SDK silently retrying it. `chat_json`
  needs the override because it already retries itself once on a broken
  response; letting the SDK retry too would multiply that into up to 6x
  the per-call timeout. Most roles use `_CHAT_TIMEOUT_SECONDS = 90.0`,
  and `LLMClient.chat_text_stream()` also enforces a total wall-clock
  stream deadline (`_STREAM_MAX_SECONDS = 150.0`) so a slow-dripping
  reasoning stream cannot run past 150s undetected by the idle socket
  timeout; `Role.ANSWER_ENGINE` — the retrieval-phase role, several small
  structured calls per request — uses `_FAST_TIMEOUT_SECONDS = 20.0`
  with that one explicit retry in `chat_json()` on both providers. See
  `retrieval-and-consult.md` for retrieval-side latency bounds.
- **Data isolation (security)**: cross-practitioner data isolation is
  enforced by Postgres itself via schema separation
  (`vault_<practitioner_id>`), not by an application-level
  `practitioner_id` filter a missing `WHERE` clause could silently
  defeat — a query that doesn't explicitly `SET search_path` to another
  practitioner's schema cannot see their rows. This is a stated security
  requirement, not an incidental implementation choice: it replaced a
  one-SQLite-file-per-practitioner design kept specifically to prevent a
  real cross-practitioner data leak documented in this project's history.
- **Reliability (billing/provider outage)**: an Anthropic account
  running out of credit degrades only the roles currently pointed at
  Anthropic (every chat-capable role, when the provider toggle is set to
  `"anthropic"`) — Embedder is structurally immune (hardcoded to
  Nebius), and `EMBEDDER_FORCE_LOCAL` exists as a documented escape
  hatch for a Nebius-side outage specifically. There is no equivalent
  automatic hatch for an Anthropic-side outage today — recovering
  requires either restoring Anthropic credit or flipping the provider
  toggle back to `"nebius"`.
- **Scalability**: explicitly out of scope — single VPS, single
  process, no load balancer, no connection pool tuning beyond defaults.
  This is a known, accepted constraint of the deployment, not an
  oversight to fix incidentally while touching this file.

## Data Model

High-level shape only — each store's actual table/node schema lives in
its owning domain file, not duplicated here.

- **Postgres** (`app/db.py`, `app/core_store.py`, `app/vault.py`) — one
  physical database, split by schema: `public` (cross-tenant data:
  admins, practitioners, routing-only directories, questionnaires, audit
  log, app settings — see [auth-and-accounts.md](auth-and-accounts.md)
  for the exact columns) and one `vault_<practitioner_id>` schema per Pro
  practitioner (that practitioner's clients, consult turns, clinical
  records — see [client-record.md](client-record.md)).
- **Neo4j** (`app/graph/store.py`) — the knowledge-library graph:
  `(:Document)-[:HAS_CHUNK]->(:Chunk)-[:MENTIONS]->(:Entity)`, plus typed
  `(:Entity)-[...]->(:Entity)` clinical relationships extracted at
  ingest time. See [ingestion.md](ingestion.md) for how these get
  populated and [retrieval-and-consult.md](retrieval-and-consult.md) for
  how they're traversed.
- **pgvector** (`app/retrieval/pgvector_store.py`) — a `chunk_embeddings`
  table duplicating every Neo4j chunk (id, text, embedding, grade,
  document title), written at ingest time, never derived from Neo4j at
  query time. See [ingestion.md](ingestion.md) and
  [retrieval-and-consult.md](retrieval-and-consult.md).
- **Hybrid Two-Tier OCR (`app/ingestion/ocr.py`)** — per-page sparse/visual
  extraction combining free local CPU OCR (`rapidocr_onnxruntime` /
  `pytesseract`) with Vision-Language Model transcription (Anthropic Vision or
  Nebius `Qwen/Qwen2.5-VL-72B-Instruct`) for handwriting and charts/dials.
- **Personalized PageRank (`app/retrieval/ppr.py`)** — pure-Python sparse
  power-iteration PPR over degree-bounded Neo4j subgraphs (`2 <= deg(e) <= 300`)
  for multi-hop `deep_research` ranking without proprietary graph-engine
  dependencies.

## Known-uncertain areas worth double-checking in the final assembly

- The Reasoner-vs-Checker refusal-strictness asymmetry mentioned in
  `specs/v16/01` is described there as "flagged as an open product decision,
  not yet changed" — I did not find a resolution for it in current code;
  worth confirming it's still open before the final doc ships.
- `specs/README.md` itself documents that the "cut a new version per real
  change" convention has not been followed since v4 — `v4` was "deployed —
  actually current" while the formal version-cut discipline lapsed. This
  doesn't affect this architecture doc (written from current code), but is
  worth knowing if the assembly pass cross-references version numbers.
