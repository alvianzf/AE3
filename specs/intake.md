# Client intake

There is no client login. The entire client-facing surface of the product is
the one-time, token-gated `/intake/[token]` page. Every other interaction a
client has with their practitioner happens through that practitioner's own
portal — the practitioner enters data on the client's behalf, or the client
fills a link the practitioner sent them. `specs/architecture.md` (if present)
states the no-client-accounts decision at the system level; this file covers
the intake mechanics themselves.

## Questionnaires

Defined in `app/core_store.py` (the shared/cross-tenant database, not a
per-practitioner vault — a questionnaire's *definition* isn't clinical
content, only a client's *answers* to it are).

Tables: `questionnaires` (id, title, version, is_active, created_by,
created_at, `practitioner_id` nullable, `kind`, `language`, `archived`) and
`questionnaire_questions` (id, questionnaire_id, ordinal, prompt,
input_type, options_json, theme, `maps_to`).

- **`practitioner_id IS NULL`** marks the admin-curated **site default**.
  At boot (`app/main.py` `lifespan`), `default_questionnaires.ensure_default_initial_questionnaires()`
  idempotently seeds the 11-section *Initial Health Questionnaire (for Women)*
  in English (`en`), Dutch (`nl`), and French (`fr`) as `kind="initial"`
  site defaults if none exist for each language.
  Any Pro practitioner can view them (`_own_or_admin_default_questionnaire_or_404`
  in `app/main.py`) but never edit them directly — edit routes 404 on
  site defaults regardless of what the UI offers. A practitioner gets
  their own editable copy via **Duplicate** / **Duplicate & Edit**
  (`core_store.duplicate_questionnaire`), which always creates the copy
  under the caller's own `practitioner_id`, even when duplicating a default.
- **`language`**: `"en"` (English), `"nl"` (Dutch), or `"fr"` (French)
  (`QUESTIONNAIRE_LANGUAGES` in `core_store.py`, default `"en"`). Controls
  the localized UI chrome on `/intake/[token]` (with an in-page language
  selector override).
- **Practitioner-owned** questionnaires (`practitioner_id` set) are private
  to that practitioner — `list_questionnaires`/`get_questionnaire` never let
  one practitioner see another's.
- **`kind`**: `"initial"` or `"followup"` (`QUESTIONNAIRE_KINDS` in
  `core_store.py`).
  - `initial` has no existing client to attach to — submitting it is what
    *creates* the client record. It must have exactly one question mapped
    to `client_name` and exactly one mapped to `client_email`
    (`_validate_questions`); optionally one each for `client_dob` and
    `client_country` (`MAPS_TO_FIELDS`). The practitioner UI
    (`web/.../practitioner/questionnaires/+page.svelte`) pre-fills these four
    mapped questions the moment "initial" is selected, still fully editable.
  - `followup` is bound to an existing client at link-creation time
    (`client_id` required in `me_create_intake_link`).
- **Versioning**: editing a questionnaire nobody has answered yet mutates it
  in place (`update_questionnaire_in_place` — same id/version). Once a real
  response exists (`vault.has_questionnaire_responses`, checked per-vault
  since responses live in the practitioner's own schema, not here), editing
  instead creates a new version (`edit_questionnaire`, new id, `version + 1`,
  old row deactivated if it was active). This means an intake link, which
  snapshots the exact `questionnaire_id` + `questionnaire_version` at
  creation (`vault.create_intake_link`), can never be corrupted out from
  under a client mid-fill by a later edit.
- **`is_active`** exists historically but is no longer an exclusivity gate —
  `_insert_questionnaire` no longer deactivates siblings, and link creation
  (`me_create_intake_link`) never reads it at all. The UI has no
  Activate/Deactivate affordance; the only practitioner-facing lifecycle
  control is **`archived`** (`PATCH /api/me/questionnaires/{id}`,
  `{archived: bool}`), which hides a questionnaire from the normal list/picker
  (`include_archived=False` by default) without touching anything already
  sent — an existing link, and `get_intake_link`'s read of its frozen
  questionnaire_id, are unaffected by archiving.

### Question types

`QUESTION_TYPES` in `core_store.py`: `text`, `number`, `date`, `choice`,
`multi_choice`, `info`, `repeater`, `file`.

- `text`/`number`/`date` — plain inputs.
- `choice`/`multi_choice` — pill-style single/multi select; optional
  `allow_other` lets the client type a free-text value folded into the
  answer at save time (never sent to the server as its own field — see
  `answersForSave()` in the intake page).
- `info` — renders the prompt as plain instructional text; captures no
  answer at all (used for consent/disclaimer paragraphs).
- `repeater` — a question with its own sub-fields (`columns`), either an
  addable/removable table (Medications) or a pre-seeded fixed grid when
  `fixed_rows` is set (Typical Workday). Answer shape is a list of
  `{column: value}` row objects.
- `file` — asks the client to attach a document as the answer itself. The
  file goes through the same intake upload endpoints every other attachment
  uses; the stored "answer" value is just the filename(s), a readable
  record of what was attached, not the bytes.

`options_json` is a polymorphic column decoded by `input_type`
(`_encode_options`/`_decode_question` in `core_store.py`): a plain list for
an ordinary choice/multi_choice, `{"choices", "allow_other"}` once "Other" is
on, or `{"columns", "fixed_rows"}` for a repeater.

## Intake links

Generated from `app/main.py`:

- `POST /api/me/questionnaires/{id}/links` (`me_create_intake_link`) — a
  `kind="questionnaire"` link. `client_id` must be omitted for an `initial`
  questionnaire (none exists yet) and is required for `followup`.
- `POST /api/me/clients/{id}/upload-links` (`me_create_upload_link`) — a
  `kind="upload"` link: no questionnaire, just a place to drop files, always
  tied to an existing client.

Both mint `secrets.token_urlsafe(32)`, record a routing pointer in
`core_store.intake_link_directory` (token → practitioner_id — no clinical
content), and store the actual link row in the practitioner's own vault
(`vault.intake_links`: token, kind, questionnaire_id/version, client_id,
`draft_answers_json`, `status`, `created_at`, `submitted_at`). `client_id` is
NULL on an `initial`-kind link until submission creates the client.

**Public routes** (`/api/intake/{token}...`, no auth) resolve through
`_active_intake_link`, which 404s an unknown token but returns **410** (not
404) once `status == "submitted"` — so the client-facing page can say
"already submitted" instead of "not found." This is the resubmission block:
once submitted, a link is permanently inert for its original purpose. A
*separate* resolver, `_intake_link_for_upload`, intentionally does **not**
410 on submission — a questionnaire-kind link's submit is also the moment
that creates the client (for `initial`), so document attachment must keep
working for a while *after* submit, or there would be no way to ever attach
files to a brand-new client's intake.

- `GET /api/intake/{token}` — returns `kind`, `draft_answers`,
  `practitioner_name`/`practitioner_logo_path` (for the letterhead), and the
  full `questionnaire` (if any).
- `PUT /api/intake/{token}` — autosave: overwrites `draft_answers_json`.
- `POST /api/intake/{token}/submit` — the one-way flip. For `upload` kind,
  just marks submitted. For a questionnaire: validates and creates the
  client (`initial` only — checks `core_store.get_client_directory_entry`
  first and 409s if that email already exists, same account-takeover guard
  `client_signup` uses), saves the response
  (`vault.save_questionnaire_response`), **folds the answers into the
  client's own RAG** (`_ingest_questionnaire_response` — chunks/embeds the
  Q/A text into `client_document_chunks`, best-effort, failure doesn't block
  submission), and marks the link submitted.
- `POST /api/intake/{token}/upload` + chunked `init`/`chunk`/`complete`
  variants — file attachment, usable before or (per above) shortly after
  submit.

### The intake page (`web/src/routes/intake/[token]/+page.svelte`)

Public, unauthenticated, themed with the practitioner's name/logo
(letterhead). Renders questions grouped into sections by `theme`
(`$lib/questionnaireSections.ts`'s `groupIntoSections`), with a heading only
when there's more than one section.

- **Autosave**: a `$effect` keyed on `JSON.stringify(answers)` (needed
  because Svelte's dependency tracking on a bare `answers` reference doesn't
  see in-place property writes from `bind:value={answers[id]}` —
  `JSON.stringify` forces it to dereference every field) debounces 1.2s then
  `PUT`s the draft. Hydration happens once per token in its own `$effect`,
  assigning `answers` exactly once to avoid a write-triggers-itself infinite
  loop that an earlier version had with repeater defaults.
- **Two-stage submit**: `submitQuestionnaire` posts `/submit` with the
  answers, then transitions `stage` from `'form'` to `'attach'` — a second,
  optional "attach any documents" screen (labs, prior reports) — before
  `finishAttach()`/`finishUpload()` sets `submitted = true` and shows the
  final "All set" card. The questionnaire's own `/submit` call already fired
  during stage one; the attach stage's "Done"/"Skip" button does not call
  `/submit` again (a second call on an already-submitted link would 410).
- **Upload-only links** (`kind === 'upload'`) skip the questionnaire
  entirely and go straight to a drag-and-drop dropzone; `finishUpload()`
  calls `/submit` once, directly.
- Direct upload is capped at `DIRECT_UPLOAD_LIMIT` (20 MB, mirrors
  `app/main.py`'s `_MAX_CLIENT_FILE_BYTES`); anything larger routes through
  `chunkedUpload()` (`$lib/chunkedUpload.ts`) against the same
  init/chunk/complete endpoints a logged-in client's own upload uses.
- `onbeforeunload` warns on close only while `saveState === 'saving'` — a
  narrow, correct fix for the real risk (a close that beats the 1.2s
  debounce), not a blanket "are you sure" on every navigation.

## Sending intake from the practitioner side

Lives in the client detail page's **Overview** tab
(`web/src/routes/(practitioner)/practitioner/clients/[id]/+page.svelte`).
This was previously split across a separate "Intake Links" tab and an
"Overview" tab that only showed the response; they were folded together
(2026-11-26) specifically because both were about the same job, and it
wasn't obvious which tab did what. The page now has three tabs instead of
four: **Overview** (what do I know about this client, how do I get more),
**Record** (clinical picture), **Sessions** (consult history).

Overview renders, top to bottom:

1. A status banner (`$derived` `status` object) picking one primary next
   action from: final report ready → open it; session in progress →
   continue; questionnaire response on file but no session → start consult;
   an open (unsubmitted) link exists → just wait; otherwise → **"Send an
   intake form"** (opens the picker below).
2. The **Intake Response** panel — the actual rendered questionnaire
   answers (see "Known gaps" below), per-`input_type` (repeater renders as
   a table; everything else through `formatAnswer`), plus any
   `intake_notes` (a clinician's own freeform notes per theme, separate
   table from the client's answers — `vault.intake_notes`).
3. The **Intake Links** section: "Send an intake form" (opens a `Select` of
   this practitioner's `followup`-kind questionnaires only — `initial`-kind
   ones aren't offered here since this client already exists; `POST
   /me/questionnaires/{id}/links`) and **"Get upload link"** (`POST
   /me/clients/{id}/upload-links`, no questionnaire picker needed). Below
   that, the list of every link ever sent to this client, each showing
   Open/Submitted status and a copy-link button while still open.

## Known gaps

Three prior audits (`user-journey-audit.md`, `journey-audit-pass-a.md`,
`journey-audit-pass-b.md` at the repo root, being relocated to `docs/`)
flagged intake-specific issues. Checked each against current code:

- **Fixed — answers now rendered.** The audits' top finding was that
  `GET /api/me/clients/{id}/intake` was fetched and silently marked the
  response "viewed" (`vault.mark_intake_viewed`) without ever rendering
  `data.intake` anywhere, so a practitioner's "unviewed intake" badge
  cleared itself before they'd actually seen the answers. Current code (see
  the `formatAnswer`/Intake Response panel above, and the inline comment at
  `+page.svelte` around the `formatAnswer` function citing this exact
  finding) renders the full questionnaire response. Resolved.
- **Fixed — chunked upload wired up.** The audits found the intake page's
  upload only ever called the direct ≤20MB endpoint, even though it told
  clients over that limit to "use the chunked upload" — a path that didn't
  exist on the frontend. `uploadOneFile()` now branches on
  `DIRECT_UPLOAD_LIMIT` and calls `chunkedUpload()` for larger files.
  Resolved.
- **Fixed — unsaved-edit warning.** The audits flagged no warning on a fast
  tab-close racing the 1.2s autosave debounce. The page now has an
  `onbeforeunload` handler gated on `saveState === 'saving'`. Resolved.
- **Fixed — Terms of Service account language.** The audits flagged a
  public ToS section describing a client "account" that doesn't exist. The
  current Terms page states plainly that clients hold no account and never
  log in. Resolved.
- **Resolved differently — "Activate/Deactivate" copy mismatch.** The
  audits found UI copy promising an active/inactive gate that
  `me_create_intake_link` never actually enforced. Rather than implement
  that gate, the feature was replaced with **Archive/Restore**
  (`archived`, not `is_active`) — honestly scoped to "hidden from my
  picker list," not "cannot be linked to." This matches the simpler, true
  behavior rather than the misleading promise. Worth a final check that no
  remaining UI text anywhere still implies archiving blocks an
  already-copied link from working (it does not, by design).
- **Only a single most-recent response is ever shown.**
  `vault.get_questionnaire_response` returns just the latest row
  (`ORDER BY submitted_at DESC LIMIT 1`); a second follow-up questionnaire's
  response replaces visibility of the first with no history list. Still
  true in current code — not addressed by either fix pass above. Worth
  deciding whether to add one.

## Technical Specs

Three storage layers, split by who can see the data:

- `app/core_store.py` — shared/cross-tenant: `questionnaires`,
  `questionnaire_questions` (definitions only, no answers), plus the
  routing-only `intake_link_directory` (token → practitioner_id, no
  clinical content at all).
- `app/vault.py` — per-practitioner: `intake_links` (the actual link
  state — draft answers, submitted flip), `questionnaire_responses`
  (submitted answers), `intake_notes` (a clinician's own freeform notes).
- Public, token-gated routes in `app/main.py` resolve a token through
  `core_store.intake_link_directory` to find the owning practitioner,
  then read/write that practitioner's own vault — see
  [api-specs.md](api-specs.md)'s "Client/Intake (no-login)" section for
  every route's method/path/request/response shape; this file covers
  the mechanics behind them, not the wire format.
- Frontend: `web/src/routes/intake/[token]/+page.svelte` (the public
  fill page) and the practitioner-side sending UI in
  `web/src/routes/(practitioner)/practitioner/clients/[id]/+page.svelte`'s
  Overview tab.
- Submission folds a questionnaire's answers into the client's own RAG
  (`_ingest_questionnaire_response` in `app/main.py`) — chunks/embeds
  the Q/A text into `client_document_chunks` via the same
  `chunk_embedding_text()` pipeline `specs/ingestion.md` documents,
  best-effort (failure doesn't block submission).

## Functional Requirements

- An `initial`-kind questionnaire must map exactly one question to
  `client_name` and exactly one to `client_email` (`_validate_questions`);
  `client_dob`/`client_country` mappings are optional. A `followup`-kind
  link must be created with an existing `client_id`.
- Editing a questionnaire with zero recorded responses mutates it in
  place; editing one with at least one response creates a new version
  instead, and the old version is deactivated if active
  (`update_questionnaire_in_place` vs `edit_questionnaire`, gated on
  `vault.has_questionnaire_responses`).
- An intake link snapshots its exact `questionnaire_id` +
  `questionnaire_version` at creation time — a later edit to that
  questionnaire must never change what an already-sent link resolves to.
- A `kind="questionnaire"` link must return HTTP 410 (not 404) from every
  public read/write route once `status == "submitted"`, so the client-
  facing page can distinguish "already submitted" from "this link never
  existed." A `kind="upload"` link's `_intake_link_for_upload` resolver
  must NOT 410 on submission, since a questionnaire's submit is also the
  moment an `initial`-kind client record gets created — file attachment
  has to keep working for some time after that submit.
- Submitting an `initial`-kind questionnaire whose mapped email already
  belongs to an existing client must 409, not silently create a
  duplicate client (`core_store.get_client_directory_entry` check,
  same guard `client_signup` uses).
- The admin-curated site-default questionnaire (`practitioner_id IS
  NULL`) must never be editable directly — every edit route 404s on it
  regardless of what the UI offers; a practitioner can only get an
  editable copy via Duplicate, which always creates it under their own
  `practitioner_id`.
- Archiving a questionnaire (`archived=true`) must hide it from the
  default list/picker only — it must never affect an already-created
  intake link's ability to be filled and submitted.

## Non-Functional Requirements

- **Security — no auth, token is the only gate.** The entire public
  surface trusts `secrets.token_urlsafe(32)` (256 bits of entropy) as
  the sole credential; there is no rate limiting or lockout on token
  guessing visible in `app/main.py`'s intake routes beyond the token
  space itself being large enough to make guessing infeasible.
  `intake_link_directory` carries no clinical content, so a leaked
  token at worst exposes one practitioner's one client's intake, not a
  system-wide credential.
- **Resubmission is blocked at the data layer, not just the UI.** The
  410-on-submitted behavior is enforced by `_active_intake_link` on
  every public route, not by the frontend hiding a submit button — a
  replayed `POST /submit` after the one-way flip gets 410 regardless of
  what the client sent.
- **Autosave latency**: the intake page debounces `PUT` calls 1.2s after
  the last edit (`$lib/` autosave `$effect`), trading write frequency
  against data-loss window on an unexpected tab close; `onbeforeunload`
  covers exactly that window (warns only while `saveState === 'saving'`).
- **Direct upload is capped at `DIRECT_UPLOAD_LIMIT` (20 MB)**, mirroring
  `app/main.py`'s `_MAX_CLIENT_FILE_BYTES` server-side cap — anything
  larger must route through the chunked `init`/`chunk`/`complete` upload
  instead of being rejected outright.
- **Best-effort RAG ingestion.** `_ingest_questionnaire_response`
  failing (embed/chunk error) must never block or fail the submission
  itself — the response is still saved and the link still marked
  submitted even if the RAG side-effect fails.

## Data Model

`app/core_store.py` (shared, cross-tenant):

- `questionnaires`: `id` (TEXT PK), `title` (TEXT), `version` (INTEGER),
  `is_active` (BOOLEAN, default FALSE — vestigial, no longer an
  exclusivity gate), `created_by` (TEXT), `created_at` (TEXT),
  `practitioner_id` (TEXT, FK → `practitioners.id`, NULL = site
  default), `kind` (TEXT, `'initial'`|`'followup'`, default
  `'followup'`), `language` (TEXT, `'en'`|`'nl'`|`'fr'`, default `'en'`),
  `archived` (BOOLEAN, default FALSE).
- `questionnaire_questions`: `id` (TEXT PK), `questionnaire_id` (TEXT,
  FK), `ordinal` (INTEGER), `prompt` (TEXT), `input_type` (TEXT — one of
  `QUESTION_TYPES`: `text`/`number`/`date`/`choice`/`multi_choice`/
  `info`/`repeater`/`file`), `options_json` (TEXT, default `'[]'`,
  polymorphic per `input_type`), `theme` (TEXT, default `'General'`),
  `maps_to` (TEXT, NULL unless this question fills `client_name`/
  `client_email`/`client_dob`/`client_country` on `initial` submission).
- `intake_link_directory`: `token` (TEXT PK), `practitioner_id` (TEXT)
  — routing only, no clinical content.

`app/vault.py` (per-practitioner):

- `intake_links`: `token` (TEXT PK), `kind` (TEXT —
  `'questionnaire'`|`'upload'`), `questionnaire_id` (TEXT, nullable),
  `questionnaire_version` (INTEGER, nullable), `client_id` (TEXT,
  nullable — NULL on an `initial`-kind link until submission creates the
  client), `draft_answers_json` (TEXT, default `'{}'`), `status` (TEXT,
  default `'active'`), `created_at` (TEXT), `submitted_at` (TEXT,
  nullable).
- `questionnaire_responses`: `id` (TEXT PK), `client_id` (TEXT),
  `questionnaire_id` (TEXT), `questionnaire_version` (INTEGER),
  `answers_json` (TEXT), `submitted_at` (TEXT), `viewed_at` (TEXT,
  nullable).
- `intake_notes`: `client_id` + `theme` (composite PK), `note` (TEXT,
  default `''`), `updated_at` (TEXT) — a clinician's own freeform notes
  per theme, distinct from the client's own questionnaire answers.
