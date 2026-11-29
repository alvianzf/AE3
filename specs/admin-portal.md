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
