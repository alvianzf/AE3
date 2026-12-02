# API Specs

## Overview

Every HTTP endpoint this app exposes, in one place, organized by the
same domain split as the other spec files. Those domain files describe
*why* a route exists and what it does; this file is the *interface*
contract — method, path, who may call it, what goes in, what comes
back, and what can go wrong. A domain file links here instead of
re-describing a route's wire shape inline.

The app is one FastAPI instance (`app/main.py`). Most routes are
registered directly in `main.py`; two modules register their own via a
`register(app)` call invoked from `main.py`'s startup — `app/auth.py`
(login/session routes) and `app/billing.py` (Stripe routes). All
responses are JSON unless noted (SSE streams, file downloads).

## Technical Specs

- **Auth mechanism**: a signed, `httponly`, `samesite=lax` cookie
  (`app/auth.py`'s `COOKIE`, written by `_set_session_cookie()`) holding
  `{role, id, ...}`, read back by `current_session(request)`. No bearer
  tokens, no `Authorization` header — every authenticated route reads
  the cookie FastAPI already parsed off the request.
- **Auth dependencies** (`app/auth.py`), used via FastAPI's `Depends()`
  on the route signature, not checked ad hoc in the handler body:
  - `require_admin` — any active admin account.
  - `require_superadmin` — an admin whose `role == "superadmin"`
    (built on top of `require_admin`).
  - `require_practitioner` — any practitioner account, any plan/status.
  - `require_pro_practitioner` — a practitioner on the Pro plan and
    approved (gates client/consult/library-upload functionality).
  - `require_admin_or_pro_practitioner`, `require_admin_or_upload_
    permitted_practitioner` — either role, used by routes both portals
    share (e.g. the shared staging/ingestion-job endpoints).
  - **Clients never authenticate at all** — no login, no session, no
    persistent account. A client's only access path is a one-time,
    token-gated `/api/intake/{token}` link (see Client/Intake below);
    the token itself, not a cookie, is the credential.
- **Streaming**: `POST /api/me/consult`, `POST /api/me/library-chat`,
  `POST /api/me/clients/{client_id}/sessions/{session_id}/documents/
  {kind}/draft`, and `POST /api/relink`/`POST /api/consolidate` (with
  `stream=true`) return Server-Sent Events (`text/event-stream`): an
  `agent_start`/`agent_done` pair per AI-team call, incremental
  `*_delta` events as text streams in, and one terminal `result` event
  — or an `error` event in its place if the pipeline fails mid-stream.
  See `retrieval-and-consult.md` for `/api/me/consult`'s own event
  shape in full.
- **Chunked uploads**: any file that can exceed the direct-upload cap
  (20 MB, `_MAX_SOURCE_UPLOAD_BYTES`/`_MAX_CLIENT_FILE_BYTES` in
  `main.py`) goes through a three-step `init` → `{upload_id}/chunk`
  (repeatable) → `{upload_id}/complete` sequence instead of one request
  — `app/uploads.py` streams each chunk to disk rather than buffering
  the whole file in memory, up to `cfg.max_upload_bytes` (200 MB). The
  same three-step shape repeats for admin library sources, a
  practitioner's own knowledge uploads, client file uploads, and
  no-login intake uploads — four parallel sets of routes, same pattern.
- **The SPA fallback** (`GET /{full_path:path}`, last route registered)
  serves the built SvelteKit `index.html` for anything not matched by a
  real API route above it — client-side routing resolves the rest.
- **File-download headers**: every route returning a `FileResponse` off
  an uploaded filename (`GET /api/sources/{id}/original`, `GET
  /api/staged/{id}/file`, `GET /api/me/clients/{client_id}/files/
  {file_id}`) builds its `Content-Disposition` header through a shared
  `_content_disposition()` helper (`app/main.py`) — an ASCII-only
  `filename="..."` fallback plus `filename*=UTF-8''...` (RFC 6266) for
  the real name. Found live, 2026-12-02: HTTP headers are
  latin-1-encoded, so a raw filename containing anything outside that
  range (an em dash, for one) crashed the whole response with
  `UnicodeEncodeError` before any bytes went out.

## Functional Requirements

- Every route that reads or writes practitioner- or client-scoped data
  must resolve the acting practitioner from the session cookie, never
  from a client-supplied id in the body/path alone — a `client_id` or
  `session_id` path param is always re-checked against
  `vault.get_client`/an ownership lookup scoped to `session["id"]`, so
  one practitioner can't address another's data by guessing an id.
- A `require_pro_practitioner`-gated route must reject a practitioner
  who is on the Basic plan or not yet approved, even with a valid
  session cookie — plan/approval state is re-checked per request, not
  cached on the cookie.
- An intake link token must resolve to exactly one active, non-expired,
  non-already-submitted link before any read or write through the
  `/api/intake/{token}...` routes succeeds (`_active_intake_link()`).
- A duplicate document upload (same content hash as an existing,
  non-superseded source) must be rejected with 409 and the existing
  source's identity, never silently re-ingested as a second copy.
- `POST /api/me/consult` and `POST /api/me/library-chat` must stream a
  terminal `error` SSE event (not a bare dropped connection or an
  unhandled 500) if the retrieval/reasoning pipeline fails mid-stream.

## Non-Functional Requirements

- **Latency**: `GET /api/health` fans its 8 downstream probes (6 chat-
  model roles + Neo4j + Postgres) out concurrently
  (`ThreadPoolExecutor`) rather than sequentially — found live, this
  endpoint took 2+ seconds run serially, almost entirely round-trip
  wait. `POST /api/me/consult` in `general_lookup` mode now runs its
  three underlying searches concurrently too (see
  `retrieval-and-consult.md`'s speed-audit entries).
- **Upload size**: direct (single-request) uploads are capped at 20 MB;
  anything larger must use the chunked upload sequence, capped at
  `cfg.max_upload_bytes` (200 MB), streamed to disk rather than held in
  memory.
- **Login throttling**: `POST /api/auth/login` tracks failed attempts
  per email (`_check_login_lockout`/`_record_login_failure` in
  `app/auth.py`) and locks out further attempts after repeated
  failures — see that module for the exact threshold/window.
- **Idempotency/consistency under races**: a duplicate-content upload
  landing between the pre-write duplicate check and the actual Neo4j
  write (two concurrent uploads of the same source) is caught at the
  database constraint level (`neo4j.exceptions.ConstraintError` →
  409), not just the earlier application-level check — a TOCTOU gap
  the application check alone can't close.
- **Privacy boundary**: a private document's chunks/content must never
  be reachable through any route by a practitioner without an explicit
  access grant (`core_store.set_document_access`), re-checked at every
  hop of graph traversal, not just at the seed/list level (see
  `retrieval-and-consult.md`).

## Data Model

This file documents no tables of its own — every route here reads or
writes the data models already owned by the relevant domain file
(`auth-and-accounts.md` for `practitioners`/`admins`/sessions,
`client-record.md` for `record_entries`/session documents,
`ingestion.md` + `knowledge-library.md` for the document/chunk/graph
schema, `intake.md` for intake links/questionnaires). The one thing
specific to the HTTP layer itself: the session cookie's payload shape
— `{role: "admin"|"practitioner", id: str, admin_role?: str}` — signed
with `itsdangerous` (`app/auth.py`'s `_serializer`), never stored
server-side as its own table.

---

## Auth & Sessions (`app/auth.py`)

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `POST /api/auth/login` | none (this *creates* the session) | `{email, password}` | `{role, id, admin_role?}` + sets session cookie | `401` wrong credentials or locked out |
| `POST /api/auth/change-password` | any session | `{current_password, new_password}` | `{ok: true}` | `401` not logged in / wrong current password; `400` new password under 8 chars |
| `POST /api/auth/logout` | none | — | `{ok: true}` + clears cookie | — |
| `GET /api/auth/me` | any session | — | `{role, id, ..., tour_completed, has_practitioner_view, name}` | `401` not logged in |
| `POST /api/auth/tour-completed` | any session | — | `{ok: true}` | `401` not logged in; `400` unknown role |

## Billing (`app/billing.py`)

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `POST /api/me/upgrade` | `require_practitioner` | — | `{url}` (Stripe Checkout session) | `404` no practitioner; `403` not yet approved |
| `POST /api/stripe/webhook` | Stripe signature (`stripe-signature` header), not a session | raw Stripe event payload | whatever `handle_webhook()` returns | `400` invalid/missing signature |
| `GET /api/me/billing-portal` | `require_pro_practitioner` | — | `{url}` (Stripe billing portal session) | `404` no Stripe customer on file |

## Admin Portal — Library (Sources, Staging, Folders, Graph) — see `admin-portal.md`, `ingestion.md`, `knowledge-library.md`

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `POST /api/sources` | admin | multipart: `kind, origin, text, replaces, file?` | created document record | `400` unreadable file/empty text; `409` duplicate |
| `POST /api/sources/upload/init` | admin or upload-permitted practitioner | `SourceUploadInit{filename, total_size, content_type}` | `{upload_id, ...}` | — |
| `POST /api/sources/upload/{upload_id}/chunk` | same | multipart chunk | `{received_bytes, ...}` | — |
| `POST /api/sources/upload/{upload_id}/complete` | same | `SourceUploadComplete{kind, origin, replaces}` | created document record | `400`/`409` as `POST /api/sources` |
| `POST /api/staged` | same | multipart: `file?, text` | staged item record | — |
| `POST /api/sources/upload/{upload_id}/stage` | same | — | staged item record (from a completed chunked upload) | — |
| `POST /api/scrape` | admin | `ScrapeBody{url, ...}` | staged/ingested record from a scraped URL | `400`/`502` scrape failure |
| `GET /api/staged` | same | — | `list[staged item]` | — |
| `GET /api/staged/{staged_id}/file` | same | — | `FileResponse` (the staged file itself) | `404` |
| `POST /api/staged/{staged_id}/stop` | same | — | `{ok}` | — |
| `DELETE /api/staged/{staged_id}` | same | — | `{ok}` | — |
| `POST /api/staged/{staged_id}/ingest` (202) | same | `StagedIngestBody` | `{job_id}` — backgrounded | `409` cancelled/duplicate |
| `POST /api/staged/ingest` | same | `StagedBatchIngestBody` | `{job_ids: [...]}` | same as above, per item |
| `GET /api/ingestion-jobs/active` | admin or pro practitioner | — | `list[job]` | — |
| `GET /api/ingestion-jobs/stats` | same | — | `{queued, running, ...}` | — |
| `GET /api/ingestion-jobs/{job_id}` | same | — | job record (status, progress step/detail) | `404` |
| `GET /api/sources` | admin | query: `search, topic, kind, min_grade, max_grade, sort, page, per_page` | `{items, total, page, ...}` | — |
| `GET /api/sources/search-content` | admin | query: `q, top_k` | `{results: [...]}` | — |
| `GET /api/facets` | admin | — | `{topics, folders, kinds, ...}` | — |
| `GET /api/graph` | admin | — | full knowledge-graph node/edge dump | — |
| `GET /api/graph/concepts` | admin | — | concept-level graph view | — |
| `GET /api/maintenance/status` | admin | — | `{running, step, ...}` | — |
| `POST /api/maintenance/stop` | admin | — | `{ok}` | — |
| `POST /api/relink` | admin | query: `stream` | SSE stream or `{ok}` once done | — |
| `POST /api/consolidate` | admin | query: `stream` | SSE stream or `{ok}` once done | — |
| `GET /api/sources/{source_id}/related` | admin | — | `{related: [...]}` | `404` |
| `GET /api/sources/{source_id}` | admin | — | full document record | `404` |
| `GET /api/sources/{source_id}/text` | admin or pro practitioner | — | `{body, passages, ...}` | `404` |
| `GET /api/sources/{source_id}/original` | same | — | `FileResponse` (archived original) | `404` no original on disk |
| `GET /api/sources/{source_id}/images` | same | — | `list[{image_id, ...}]` | `404` |
| `GET /api/sources/{source_id}/images/{image_id}` | same | — | image bytes | `404` |
| `PATCH /api/sources/{source_id}` | admin | `GradeUpdate{grade}` | updated record | `404` |
| `DELETE /api/sources/{source_id}` | admin | — | `{ok}` | `404` |
| `PATCH /api/sources/{source_id}/folder` | admin | `FolderUpdate{folder_path}` | updated record | `404` |
| `PATCH /api/sources/{source_id}/topics` | admin | `TopicsUpdate{topics}` | updated record | `404` |
| `GET /api/doc-types` | none (static reference list) | — | `{doc_types: [...]}` | — |
| `PATCH /api/sources/{source_id}/doc-type` | admin | `DocTypeUpdate{doc_type}` | updated record | `404` |
| `PATCH /api/sources/{source_id}/uploaded-by` | admin | `UploadedByUpdate{uploaded_by}` | updated record | `404` |
| `POST /api/library/folders` | admin | `FolderCreate{path}` | created folder | — |
| `POST /api/library/folders/delete` | admin | `FolderDelete{path}` | `{ok}` | `400` non-empty folder, depending on implementation |
| `POST /api/library/folders/rename` | admin | `FolderRename{old_path, new_path}` | `{ok}` | — |
| `PATCH /api/sources/{source_id}/privacy` | admin | `PrivacyUpdate{is_private}` | updated record | `404` |
| `POST /api/library/folders/privacy` | admin | `FolderPrivacyUpdate{path, is_private}` | `{ok}` | — |
| `GET /api/sources/{source_id}/access` | admin | — | `list[practitioner_id]` with access | `404` |
| `PUT /api/sources/{source_id}/access` | admin | `AccessUpdate{practitioner_ids}` | `{ok}` | `404` |
| `GET /api/coverage` | admin | — | `list[{topic, coverage, ...}]` | — |
| `GET /api/audit` | admin | — | `list[audit entry]` | — |

## Admin Portal — Practitioners, Clients, Questionnaires, Superadmin — see `admin-portal.md`

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/superadmin/admins` | superadmin | — | `list[admin]` | — |
| `POST /api/superadmin/admins` | superadmin | `AdminCreate` | created admin | — |
| `PUT /api/superadmin/admins/{admin_id}/role` | superadmin | `AdminRoleUpdate{role}` | updated admin | `404` |
| `POST /api/superadmin/admins/{admin_id}/suspend` | superadmin | — | updated admin | `404` |
| `POST /api/superadmin/admins/{admin_id}/reactivate` | superadmin | — | updated admin | `404` |
| `PUT /api/superadmin/admins/{admin_id}/link-practitioner` | superadmin | `AdminLinkPractitioner{practitioner_id}` | updated admin | `404` |
| `GET /api/superadmin/dedicated-endpoints` | superadmin | — | `list[endpoint]` | — |
| `POST /api/superadmin/dedicated-endpoints/{endpoint_id}/start` | superadmin | — | `{ok}` | `404` |
| `POST /api/superadmin/dedicated-endpoints/{endpoint_id}/stop` | superadmin | — | `{ok}` | `404` |
| `GET /api/superadmin/llm-provider` | superadmin | — | `{provider}` | — |
| `POST /api/superadmin/llm-provider` | superadmin | `LLMProviderUpdate{provider}` | `{provider}` | — |
| `GET /api/superadmin/audit-log` | superadmin | query: `page, per_page` | `{items, total}` | — |
| `GET /api/admin/notifications` | admin | — | `{items: [...]}` | — |
| `GET /api/admin/practitioners` | admin | query: `status` | `list[practitioner]` | — |
| `POST /api/admin/practitioners` | admin | `AdminPractitionerCreate` | created practitioner | — |
| `POST /api/admin/practitioners/{practitioner_id}/approve` | admin | — | updated practitioner | `404` |
| `POST /api/admin/practitioners/{practitioner_id}/reject` | admin | — | updated practitioner | `404` |
| `POST /api/admin/practitioners/{practitioner_id}/suspend` | admin | — | updated practitioner | `404` |
| `PUT /api/admin/practitioners/{practitioner_id}/plan` | admin | `PlanUpdate{plan}` | updated practitioner | `404` |
| `POST /api/admin/practitioners/{practitioner_id}/can-upload-library` | admin | `CanUploadLibraryUpdate{can_upload}` | updated practitioner | `404` |
| `GET /api/admin/stats` | admin | — | dashboard stats | — |
| `GET /api/admin/system-usage` | admin | — | token/usage stats | — |
| `GET /api/admin/practitioners/{practitioner_id}/client-count` | admin | — | `{count}` | `404` |
| `GET /api/admin/clients` | admin | — | `list[client]` across all practitioners | — |
| `POST /api/admin/clients/{practitioner_id}/{client_id}/suspend` | admin | — | `{ok}` | `404` |
| `POST /api/admin/clients/{practitioner_id}/{client_id}/reactivate` | admin | — | `{ok}` | `404` |
| `GET /api/admin/questionnaires` | admin | — | `list[questionnaire]` (owner-tagged) | — |
| `GET /api/admin/questionnaires/{questionnaire_id}` | admin | — | questionnaire record | `404` |
| `POST /api/admin/questionnaires` | admin | `QuestionnaireIn{title, questions, kind}` | created questionnaire | — |
| `POST /api/admin/questionnaires/{questionnaire_id}` | admin | `QuestionnaireIn` | updated questionnaire | `404` |

## Public Site — see `public-site.md`

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/practitioners` | none | query: `specialty, language` | `list[practitioner]` (public directory fields only) | — |
| `POST /api/practitioners` | none | signup form body | created (pending) practitioner | — |
| `GET /api/practitioners/{practitioner_id}` | none | — | public practitioner profile | `404` |
| `POST /api/practitioners/{practitioner_id}/contact` | none | `ContactSubmission{name, email, message}` | created contact submission | `404` practitioner not approved/doesn't exist |
| `POST /api/contact` | none | `SiteContactSubmission{name, email, message}` | `{ok: true}` (logged via `core_store.log`, not a stored inbox row) | `400` malformed email |
| `GET /directory` | none | — | `RedirectResponse` to the practitioner directory page | — |
| `GET /{full_path:path}` | none | — | `FileResponse` — SvelteKit SPA fallback | — |

## Practitioner Portal — Profile, Contacts, Notifications, Own Knowledge — see `auth-and-accounts.md`, `knowledge-library.md`

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/me/profile` | practitioner | — | profile record | — |
| `PUT /api/me/profile` | practitioner | whitelisted profile fields (JSON body) | updated profile | `400` invalid field |
| `GET /api/me/contacts` | practitioner | query: `status` | `list[contact submission]` | — |
| `GET /api/me/notifications` | practitioner | — | `{items: [...]}` | — |
| `PATCH /api/me/contacts/{submission_id}` | practitioner | `ContactStatusUpdate{status}` | updated submission | `404` |
| `GET /api/me/knowledge` | pro practitioner | — | `list[own uploaded source]` | — |
| `GET /api/me/knowledge/scopes` | pro practitioner | — | `{folders, topics}` available to scope retrieval to | — |
| `PUT /api/me/knowledge/{source_id}/weight` | pro practitioner | `SourceWeightIn{weight}` | `{ok}` | `404` |
| `POST /api/me/knowledge/stage` | pro practitioner | multipart: `file?, text` | staged item | — |
| `GET /api/me/knowledge/stage` | pro practitioner | — | `list[own staged item]` | — |
| `POST /api/me/knowledge/stage/{staged_id}/stop` | pro practitioner | — | `{ok}` | — |
| `DELETE /api/me/knowledge/stage/{staged_id}` | pro practitioner | — | `{ok}` | — |
| `POST /api/me/knowledge/stage/{staged_id}/ingest` (202) | pro practitioner | `StagedIngestBody` | `{job_id}` | `409` |
| `DELETE /api/me/knowledge/{source_id}` | pro practitioner | — | `{ok}` | `404` |

## Practitioner Portal — Clients, Consult, Sessions, Record — see `retrieval-and-consult.md`, `client-record.md`

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/me/clients` | pro practitioner | — | `list[client]` | — |
| `POST /api/me/clients` | pro practitioner | `NewClient{name, email, dob?, country?}` | created client | — |
| `GET /api/me/clients/{client_id}` | pro practitioner | — | client record | `404` |
| `DELETE /api/me/clients/{client_id}` | pro practitioner | — | `{ok}` | `404` |
| `POST /api/me/consult` | pro practitioner | `MeConsult{client_id, question, min_grade, run_check, session_id?, retrieval_mode, folder?, topic?}` | **SSE stream**: `agent_start`/`agent_done`/`answer_delta`/`result`/`error` | `404` no such client; mid-stream `error` event on pipeline failure |
| `GET /api/me/library-chat` | pro practitioner | — | `list[past library-chat turn]` | — |
| `POST /api/me/library-chat` | pro practitioner | `LibraryChatIn{question, ...}` | **SSE stream**, same event shape as consult | — |
| `GET /api/me/sessions/recent` | pro practitioner | — | `list[recent session]` across clients | — |
| `GET /api/me/clients/{client_id}/sessions` | pro practitioner | — | `list[session]` for that client | `404` |
| `POST /api/me/clients/{client_id}/sessions/init` | pro practitioner | — | created session record | `404` |
| `GET /api/me/clients/{client_id}/sessions/{session_id}` | pro practitioner | — | session record | `404` |
| `PATCH /api/me/clients/{client_id}/sessions/{session_id}/status` | pro practitioner | `SessionStatusUpdate{status}` | updated session | `404` |
| `PUT /.../documents/{kind}` | pro practitioner | `DocumentIn{content, status}` | saved document | `400` invalid status transition; `404` |
| `GET /.../documents/{kind}/pdf` | pro practitioner | — | `Response` (PDF bytes) | `404` |
| `POST /.../documents/{kind}/draft` | pro practitioner | `DocumentDraftIn{instruction?}` | **SSE stream** (AI-drafted document, `[K#]`-style citation markers unresolved) | — |
| `POST /.../assets` | pro practitioner | multipart `file` | created session asset | — |
| `GET /.../assets/{asset_id}` | pro practitioner | — | `FileResponse` | `404` |
| `POST /.../summary` | pro practitioner | — | session summary record | `404` |
| `GET /api/me/clients/{client_id}/documents` | pro practitioner | — | `list[session document]` | `404` |
| `GET /api/me/clients/{client_id}/intake` | pro practitioner | — | intake responses for that client | `404` |
| `PUT /api/me/clients/{client_id}/intake/notes` | pro practitioner | `IntakeNoteIn{notes}` | `{ok}` | `404` |
| `GET /api/me/clients/{client_id}/entries` | pro practitioner | — | `list[record_entries row]` | `404` |
| `POST /api/me/clients/{client_id}/entries` | pro practitioner | `RecordEntryIn{kind, content}` | created entry | `404` |
| `DELETE /api/me/clients/{client_id}/entries/{entry_id}` | pro practitioner | — | `{ok}` | `404` |
| `GET /api/me/clients/{client_id}/record` | pro practitioner | — | the unified Record tab payload | `404` |
| `GET /api/me/clients/{client_id}/files` | pro practitioner | — | `list[client file]` | `404` |
| `GET /api/me/clients/{client_id}/files/{file_id}` | pro practitioner | — | `FileResponse` | `404` |
| `POST /api/me/clients/{client_id}/files` | pro practitioner | multipart `file` | created file record | `404` |
| `POST /.../files/upload/init` | pro practitioner | `ClientFileUploadInit` | `{upload_id}` | — |
| `POST /.../files/upload/{upload_id}/chunk` | pro practitioner | multipart chunk | `{received_bytes}` | — |
| `POST /.../files/upload/{upload_id}/complete` | pro practitioner | — | created file record | `404`/`400` |

## Questionnaires & Intake Links (practitioner-authored) — see `intake.md`

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/me/questionnaires` | pro practitioner | query: `include_archived` | `list[questionnaire]` | — |
| `GET /api/me/questionnaires/{questionnaire_id}` | pro practitioner | — | questionnaire record | `404` |
| `POST /api/me/questionnaires` | pro practitioner | `QuestionnaireIn{title, questions, kind}` | created questionnaire | — |
| `POST /api/me/questionnaires/{questionnaire_id}/edit` | pro practitioner | `QuestionnaireIn` | updated questionnaire | `404` |
| `POST /api/me/questionnaires/{questionnaire_id}/duplicate` | pro practitioner | — | duplicated questionnaire | `404` |
| `PATCH /api/me/questionnaires/{questionnaire_id}` | pro practitioner | `QuestionnaireArchiveIn{archived}` | updated questionnaire | `404` |
| `POST /api/me/questionnaires/{questionnaire_id}/links` | pro practitioner | `IntakeLinkIn{...}` | created intake link (`{token, url, ...}`) | `404` |
| `POST /api/me/clients/{client_id}/upload-links` | pro practitioner | — | created upload-kind intake link | `404` |
| `GET /api/me/clients/{client_id}/links` | pro practitioner | — | `list[intake link]` for that client | `404` |

## Client/Intake — no login, token-gated — see `intake.md`

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/intake/{token}` | token only | — | questionnaire + any saved draft answers | `404`/`410` invalid, expired, or already-submitted token |
| `PUT /api/intake/{token}` | token only | `IntakeDraftIn{answers: dict}` | `{saved: true}` (autosave) | same as above |
| `POST /api/intake/{token}/submit` | token only | `IntakeSubmitIn{answers: dict}` | `{submitted: true, client_id?}` | same as above; `404` questionnaire deleted since link creation |
| `POST /api/intake/{token}/upload` | token only | multipart `file` | `{ok}`/created file record | token errors as above |
| `POST /api/intake/{token}/upload/init` | token only | `IntakeUploadInit` | `{upload_id}` | — |
| `POST /api/intake/{token}/upload/{upload_id}/chunk` | token only | multipart chunk | `{received_bytes}` | — |
| `POST /api/intake/{token}/upload/{upload_id}/complete` | token only | — | created file record | — |

Re-submitting an already-submitted link's token returns the "already
submitted" error rather than accepting a second answer set — enforced
by `_active_intake_link()`'s status check, shared by every route above.

## Infrastructure

| Method & Path | Auth | Request | Response | Errors |
|---|---|---|---|---|
| `GET /api/health` | none | — | `{status, uptime_seconds, checks: {neo4j, postgres, ai_team}, process, disk, stats}` | never raises — a failed sub-probe reports `ok: false` inline, doesn't fail the whole response |
