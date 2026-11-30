# Admin portal

Routes under `web/src/routes/(admin)/admin/`: `library`, `users`, `clients`,
`questionnaires`, `settings`, `audit`, plus the dashboard (`+page.svelte`)
and a per-practitioner detail page (`[id]/`). Backed by `/api/admin/*` and
`/api/superadmin/*` in `app/main.py`. Role/plan gating for who can reach
these routes is covered in `specs/auth-and-accounts.md` — this doc covers
what each screen actually does.

## Library Studio (`/admin/library`)

The largest single screen in the app (`library/+page.svelte`, ~5,800
lines). Most of its current shape was built incrementally across
`specs/v15`'s numbered docs — useful as a starting map, but v15 shipped in
many small increments, so treat the current code as ground truth over any
one v15 doc.

**Two top-level view modes**, switched via `mainTab` (`'library' | 'tags' |
'graph'`):

- **Folders** — admin-curated folder hierarchy over documents
  (`Document.folder_path`, a plain string prefix — `specs/v6.8`). Three
  sub-view-modes (icons/list/columns, persisted to `localStorage`), finder-
  style breadcrumb navigation, drag-drop move, and 2D rubber-band
  multi-select over folders/documents (`specs/v15/14`,`/17`).
- **Tags & Categories** — a second, independent organizational axis
  (categories with an `__untagged__` bucket), its own search, its own
  "New category" action. Folders and Tags are dual windows into the same
  document set, not a hierarchy of each other — a document can sit in one
  folder and under one or more categories simultaneously.

A third tab, **Graph view**, renders two switchable layers client-side: a
document/folder node-link graph, and a concept graph (typed
`Entity->Entity` relationships from Neo4j, bounded by relationship degree,
`GET /api/graph/concepts`) — hand-rolled on d3-force/d3-drag/d3-zoom
(`specs/v6.13`), with data-volume-scaled node sizing, spatial cluster
separation, and click-to-bloom expansion added in `specs/v15`.

**Ingestion.** Every upload — single file, multi-file form dialog, or a
direct OS drag-drop onto the Library window — auto-queues for ingestion
immediately; there is no separate "staged for review, click Ingest" step
(that manual queue was removed in `specs/v6.12`). An in-progress item shows
as a progress-bar card right in the grid at the root level, backed by
`GET /api/ingestion-jobs/stats` (queued/processing counts, chars still
waiting, an ETA extrapolated from the last 10 completed jobs' real
durations) and per-job SSE progress. In-flight ingestion can be aborted
(stop button, `specs/v15/13`). After ingestion completes, a placement
dialog offers AI-suggested folder/tag placement, which the admin can accept
or override (`specs/v15/05`, `/12`) — the admin's placement is always final,
same as the original `v6.8` design.

**Graph-maintenance operations**, both admin-only and both streamed live
over SSE (`POST /api/relink`, `POST /api/consolidate` in `app/main.py`,
triggered via the Library window's `⋮` menu → "Relink unlinked" /
"Consolidate entities", `specs/v15/16`):

- **Relink** — finds documents whose entities never got connected into the
  broader graph and re-runs the connection step.
- **Consolidate** — merges duplicate `Entity` nodes (`merge_entities()` in
  `app/graph/store.py`), which calls Neo4j's `apoc.merge.relationship` — this
  requires the APOC plugin to be installed on the Neo4j instance
  (`DEPLOY.md` flags this explicitly: without APOC, ingestion/retrieval/the
  rest of the Library work fine, only Consolidate fails, loudly).

Both show a progress dialog with live step detail while running, not just a
spinner.

## User and practitioner-application management (`/admin/users`, `/admin/clients`)

Two tabs under Users:

- **Practitioners** — search box, approve/reject pending applications
  (`POST /api/admin/practitioners/{id}/approve|reject`), suspend/reactivate
  an approved practitioner (same endpoint family + `suspend`), per-row
  Basic/Pro plan select (`PUT .../plan`), and a per-row `can_upload_library`
  toggle. A `clients` count column (Pro practitioners only) is computed
  client-side in `+page.ts` from the already-fetched `/api/admin/clients`
  response (grouped by `practitioner_id`), not via N separate
  `GET /api/admin/practitioners/{id}/client-count` calls.
- **Admins** — superadmin-only to mutate (a plain admin sees this tab
  read-only): create an admin (`POST /api/superadmin/admins`), change role
  admin↔superadmin (`PUT .../role`, refuses to demote the last active
  superadmin), suspend/reactivate (`POST .../suspend|reactivate`, same
  last-superadmin guardrail), and link/unlink an admin to an existing
  practitioner profile (`PUT .../link-practitioner`).

`/admin/clients` is a separate, read-only roster page (moved out of the
Users tabs, per a UX-implementation-spec cited in the component) listing
every client across every Pro practitioner's vault, searchable by
name/email/practitioner, with per-row suspend/reactivate
(`POST /api/admin/clients/{practitioner_id}/{client_id}/suspend|reactivate`).
The page's own copy is explicit that this is "a read-only roster... clients
hold no account of their own" — consistent with clients never logging in
(`specs/auth-and-accounts.md`).

## Settings (`/admin/settings`)

Superadmin-gated for the mutating actions, visible to any admin for
reading:

- **LLM provider toggle** — a single Nebius/Anthropic switch
  (`GET`/`POST /api/superadmin/llm-provider`) that flips which provider every
  Anthropic-mappable role resolves to; see `specs/architecture.md` for what
  each role maps to and why Embedder is excluded from this toggle entirely.
- **System health** — renders `GET /api/health`'s per-check breakdown
  (Neo4j, Postgres, each of the five chat-model roles individually, with
  ping times) as a table, not just a pass/fail banner.
- **Per-agent token usage** (`specs/v14`) — `GET /api/admin/system-usage`,
  polled every 30s client-side. Tracks prompt/completion/total tokens and
  share-of-total per role (`app/token_tracker.py`), rendered via
  `UsageChart.svelte` — a hand-rolled SVG chart with interactive hover
  crosshairs/tooltips and a Table/Graph view toggle, color-coded per agent
  role for consistent visual identity across both views.

## Questionnaires (`/admin/questionnaires`)

Admin-authored default questionnaires (practitioners can own their own
variants — see `specs/v6.7`). The builder supports five question types
(`text`, `number`, `date`, `choice`, `multi_choice`) with a `theme` grouping
field, round-tripping all of these through create/edit — this was a real gap
in earlier code (the builder used to hardcode every question to
`{prompt, input_type: 'text'}` on save, silently flattening typed/themed
questions on edit) that has since been fixed; current code reads/writes
`input_type`, `options`, and `theme` faithfully.

## Audit log (`/admin/audit`)

Two genuinely separate trails, shown as tabs:

- **Library events** — `GET /api/audit`, Neo4j-backed (`store.audit()`),
  scoped explicitly to library/knowledge-base changes (who changed what in
  the knowledge base). Visible to any admin.
- **Admin actions** — `GET /api/superadmin/audit-log`, Postgres-backed
  (`core_store.log()` / `list_audit_events()`), covering practitioner
  approvals/suspensions, plan changes, and admin-account management
  (create/role-change/suspend, link changes), paginated server-side.
  Superadmin-only — a plain admin's tab list omits this tab entirely rather
  than showing it empty.

Both tabs have independent client-side search over whatever page is
loaded, and a shared `actionTone()` heuristic colors rows (destructive
actions like suspend/reject read as a warning, positive transitions like
approve/reactivate read as confirmation) based on pattern-matching the
action string, since neither backend trail tags a severity itself.

## Technical Specs

- **Frontend**: `web/src/routes/(admin)/admin/{library,users,clients,
  questionnaires,settings,audit}/+page.svelte`, `[id]/` (per-practitioner
  detail), plus the dashboard `+page.svelte`. `library/+page.svelte`
  (~5,800 lines) is by far the largest — owns the Folders/Tags/Graph
  `mainTab` switcher, upload staging, and the relink/consolidate menu.
- **Backend**: `/api/admin/*` and `/api/superadmin/*` routes in
  `app/main.py` — full method/path/request/response table in
  [api-specs.md](api-specs.md)'s "Admin — Library" and "Admin —
  Practitioners/Clients/Questionnaires/Superadmin" sections; this file
  doesn't restate those shapes.
- **Storage split**: library content (documents/folders/topics/entities,
  `GET /api/audit`'s trail) lives in Neo4j via `app/graph/store.py`.
  Practitioner/admin/client accounts, plans, and the admin-action audit
  trail (`GET /api/superadmin/audit-log`) live in Postgres via
  `app/core_store.py`.
- **External dependency**: entity consolidation (`POST /api/consolidate`
  → `store.merge_entities()`) calls Neo4j's `apoc.merge.relationship` —
  requires the APOC plugin. Every other admin-portal operation works
  without it; only Consolidate fails if APOC isn't installed.
- **Graph-maintenance jobs** (`/api/relink`, `/api/consolidate`) stream
  progress over SSE rather than running as one blocking request —
  same transport as ingestion-job progress.

## Functional Requirements

- An admin can approve, reject, suspend, or reactivate a practitioner
  application (`POST /api/admin/practitioners/{id}/approve|reject|
  suspend|reactivate`); a suspended practitioner's plan/
  `can_upload_library` grant persist but their account can't sign in
  (enforced in `specs/auth-and-accounts.md`, not here).
- A superadmin can create an admin account, change an admin's role
  between `admin`/`superadmin`, and suspend/reactivate one — each of
  these refuses to demote or suspend the last active superadmin
  (`app/core_store.py`'s guard, not just a UI check).
- A superadmin can link exactly one practitioner profile to an admin
  account (`admins.linked_practitioner_id`) and unlink it; this is
  one-directional and optional, never required.
- Every document upload (single file, multi-file, or OS drag-drop)
  auto-queues for ingestion with no separate manual "ingest" step.
  In-flight ingestion is abortable per-job.
- After ingestion, the admin is offered an AI-suggested folder/tag
  placement, which they can accept or override; the admin's own choice
  is always what's actually saved, never silently replaced by the
  suggestion.
- Relink and Consolidate are admin-only, Library-window-triggered
  operations with live SSE progress, not silent background jobs.
- The Library Studio's three `mainTab` modes (Folders/Tags/Graph) are
  views over one shared document set — switching tabs never duplicates
  or loses data, and a document can belong to one folder and multiple
  topic categories simultaneously.
- The audit log's two trails (library-events, admin-actions) are
  genuinely separate stores; a plain admin never sees the admin-actions
  tab at all (not shown empty — omitted).

## Non-Functional Requirements

- **Visibility over admin actions**: every mutating admin/superadmin
  action that touches shared accounts or plans is written to
  `core_store.audit_events` (`log()`), independent of the Neo4j-backed
  library audit trail — a security/accountability requirement, not
  just a UX nicety.
- **No silent plugin failure**: Consolidate's APOC dependency is
  documented explicitly in `DEPLOY.md` so a missing plugin surfaces as
  a loud, specific failure on that one operation rather than a
  mysterious error reachable only by trial and error.
- **Scale within one process**: `GET /api/admin/system-usage` is polled
  client-side every 30s, not pushed — acceptable at this app's current
  admin-user count; would need a push mechanism (SSE/websocket) if
  many admins had the Settings page open simultaneously.
- **Destructive-action guardrails**: the last-superadmin-demotion/
  suspension guard above is a hard invariant enforced at the data layer
  (`core_store.py`), not just a disabled button client-side — the API
  itself refuses the request.

## Data Model

**Postgres** (`app/core_store.py`):
- `practitioners`: `id, email (unique), password_hash, name, status
  ('pending'|'approved'|'suspended'|...), plan ('basic'|'pro'),
  can_upload_library BOOLEAN, photo_path, bio, specialties_json,
  languages_json, years_experience, consultation_price_cents,
  stripe_customer_id, stripe_subscription_id, stripe_status,
  tour_completed BOOLEAN, created_at, approved_at`.
- `admins`: role (`admin`|`superadmin`), `tour_completed`,
  `linked_practitioner_id` (nullable FK → `practitioners.id`,
  one-directional).
- `audit_events`: `id, ts, actor, action, detail` — admin/practitioner
  actions on shared data only (approvals, plan changes, library edits,
  questionnaire edits); never client names or clinical content, which
  stay in each vault's own separate `audit_events` table instead.
  Indexed on `ts`.
- `staged_sources`: an uploaded/pasted item reviewable before an admin
  promotes it into the knowledge graph — `id, kind ('file'|'text'|
  'scraped_url'), filename, pages_json` (plus more columns not listed
  here; see `specs/ingestion.md` for the full staged-review shape).

**Neo4j** (`app/graph/store.py`):
- `(:Document)`: `id, title, filename, kind, origin, grade,
  source_card_summary, ingested_at, content_hash, body, topics
  (string[]), author, published, reference, page_count, char_count,
  passage_count, folder_path, is_private, owner_practitioner_id,
  doc_type, uploaded_by`. `folder_path` is a plain string path
  (normalized by `store.normalize_folder_path()`), not a graph edge to
  a `:Folder` node — a folder is "real" in the UI either because a
  `Document.folder_path` references it or because an explicit
  `(:Folder {path})` node exists ahead of any document landing there
  (`store.facets()` unions both).
- `(:AuditEvent)`: `id, ts, actor, action, detail` — the library-events
  audit trail (`store.log()`/`store.audit()`), distinct from Postgres's
  `audit_events` table above.
- Concept-graph read (`GET /api/graph/concepts`) queries typed
  `(:Entity)-[:RELATIONSHIP_TYPE]->(:Entity)` edges directly; no
  separate graph-view-specific node/relationship type exists.

## Known gaps

`specs/known-superadmin-gaps.md` (dated 2026-09-16) lists seven gaps found
in a read-only audit of the admin portal at that time. Checking each
against current code, **all seven have since been fixed**:

1. *Admin-action audit trail had no read path* — fixed: `GET
   /api/superadmin/audit-log` plus the Audit page's "Admin actions" tab
   (above).
2. *Admin-account management existed on the backend with no UI* — fixed:
   the Admins tab's create/role/suspend/reactivate controls (above).
3. *No AI-pipeline/system health visibility in the admin UI* — fixed: the
   Settings page's System health section surfaces `/api/health` per-role.
4. *Questionnaire builder silently discarded non-text question types* —
   fixed (above).
5. *No client account management at all* — fixed: the `/admin/clients` page
   and its suspend/reactivate actions.
6. *Practitioner list had no search and no client-count column* — fixed:
   both are present on `/admin/users`' Practitioners tab.
7. *`/api/relink`/`/api/consolidate` had no UI trigger* — fixed: the Library
   window's maintenance menu, with live SSE progress.

No new gaps of comparable severity turned up during this pass, but this was
not an exhaustive operator walkthrough the way the original gaps doc was —
worth a fresh read-only audit at some point rather than assuming nothing
has drifted since.

## Flags for the final assembly pass

- All seven items in `specs/known-superadmin-gaps.md` are now fixed per
  current code (detailed above) — the final assembly should treat that
  entire doc as superseded/historical rather than carrying any of its gaps
  forward as still-open.
- I did not find a dedicated spec describing the "Copy for email" Client
  Report button (`DocumentPane.svelte`, added in `671aae7`) — it's
  practitioner-portal-adjacent, not admin-portal, so I left it out of this
  doc; flagging in case the practitioner/consult-domain doc should mention
  it and hasn't yet.
- `specs/v15/README.md` and its numbered docs describe most of the Library
  Studio in real detail and were a good map, but v15 shipped across 21
  numbered docs over time — I verified the major claims (dual Folders/Tags
  windows, graph view, multi-file upload, placement dialog, relink/
  consolidate SSE) against current source rather than re-deriving every
  detail from the docs; a line-by-line reconciliation wasn't in scope here.
