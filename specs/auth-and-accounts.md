# Auth and accounts

Three roles: admin, practitioner, client. Only the first two ever hold a
logged-in account — see "Clients never log in" below.

## Session mechanism — `app/auth.py`

A session is a signed `itsdangerous` cookie (`fhc_session`, 12h max age)
carrying `{"role", "id"}` (plus `admin_role` for admins). There is no
server-side session store — any process can verify the cookie on its own
with the shared `session_secret`. This is not FastAPI middleware: routes opt
into auth individually via `Depends(require_*)`, since public routes
(directory, signup, contact) must stay reachable with no cookie at all.

Login (`POST /api/auth/login`) tries admin, then practitioner, in that
order, by email. Rate-limited: 5 failed attempts per email locks that email
out for 15 minutes (in-memory, `_failed_logins` — no persistence needed
across a restart, and the app is a single process).

Both `require_admin` and `require_practitioner`/`require_pro_practitioner`
re-check the account's live status against the database on every request
(not just the cached cookie claim) — a suspension or demotion takes effect
immediately rather than after the existing cookie expires.

### Clients never log in

Clients have no password-based login path at all. `core_store`'s
`client_directory` table and `vault.get_client`'s `password_hash` field
still exist structurally (an intake submission creates a client record),
but nothing reads that hash for authentication anymore — `app/auth.py`'s own
login handler comment is explicit: "Clients never log in at all — the
product decision is that a client's only interaction with the app is a
one-time `/intake/[token]` link... never a persistent account." The
`(client)` route group and every client-facing API route were removed in
commit `671aae7`. See `specs/architecture.md` for the portal-level
consequence of this.

### Admins acting as practitioners

An admin account can act as a practitioner directly, under its own id — not
via a second linked practitioner record with its own login. `_admin_session_or_none()`
lets an active admin session pass `require_practitioner`/`require_pro_practitioner`
transparently: on first use, it lazily runs `vault.ensure_schema(admin_id)`
and `core_store.get_or_create_admin_practitioner_profile(admin_id, name)`,
auto-provisioning a `practitioners` row for that admin id that starts
`approved`/`pro` (no approval step needed — an admin is already the highest
trust level in the app). This profile uses a synthetic, collision-free email
(`admin-<id>@internal.local`) and a random never-verified password hash; it's
never logged into on its own, only reached through the admin's existing
session. The cookie's role stays `"admin"` throughout — this is not a role
swap, just letting the admin role through the practitioner gates too. A
per-admin `Lock` (`_admin_vault_locks`) guards the first-time provisioning
against a real concurrency bug: a practitioner-portal page load fires
several parallel requests, and Postgres's `CREATE SCHEMA IF NOT EXISTS`
isn't safe under true concurrency (two threads can both pass the existence
check, then race to create it).

This is also how a superadmin links an existing admin account to an
*existing, separate* practitioner profile (`set_admin_linked_practitioner`,
`admins.linked_practitioner_id`) — a different, optional mechanism from the
auto-provisioned one above, surfaced as a dropdown on the Admins tab of
`/admin/users`. `GET /api/auth/me`'s `has_practitioner_view` is `true` for
every active admin (not just linked ones), since any admin can already act
as a practitioner via the id-based path — it drives whether the portal
switcher shows in the nav rail.

## Practitioner approval workflow

`practitioners.status` is one of `pending` / `approved` / `rejected` /
`suspended` (`core_store.STATUSES`). Signup creates a `pending` row
(`create_practitioner_pending`). An admin transitions status via
`POST /api/admin/practitioners/{id}/approve|reject|suspend`
(`core_store.approve_practitioner`/`reject_practitioner`/`suspend_practitioner`),
each logged to the Postgres `audit_events` table via `core_store.log()`.
There are no dead-end states: a rejected or suspended practitioner can
always be re-approved later.

- `pending` and `rejected` practitioners can still log in — to see their own
  application status — but are blocked from anything behind
  `require_pro_practitioner` (real consults, real clients) and from
  `POST /api/me/upgrade` (Stripe checkout requires `status == "approved"`
  first; `billing.py`'s upgrade handler enforces this explicitly, closing a
  gap where a pending/rejected applicant could otherwise reach Pro checkout
  ahead of review).
- `suspended` practitioners are blocked from logging in at all
  (`require_practitioner`'s live DB check, and `login()`'s own
  `status != "suspended"` guard).

## Plans — Basic vs Pro

`practitioners.plan` is `basic` or `pro` (`core_store.PLANS`). Pro is what
unlocks the actual consult pipeline:

- `auth.require_pro_practitioner` gates ~40 routes behind **all** of:
  `status == "approved"`, `plan == "pro"`, and
  `stripe_status not in ("past_due", "blocked")` — a Pro practitioner whose
  Stripe subscription has lapsed into `past_due` loses access immediately,
  not just at the next renewal attempt.
- Basic practitioners have no consults, no client vault access, and no
  per-source weighting page.
- Library *read* access for a Pro practitioner (`require_admin_or_pro_practitioner`)
  is granted on the reasoning that they already implicitly see library
  content through their own consults/weighting — this does not extend to
  Basic practitioners, who get neither.
- Library *write* access (`require_admin_or_upload_permitted_practitioner`)
  is a separate, explicit per-practitioner grant (`can_upload_library`, see
  below) layered on top of Pro-in-good-standing — writing to the shared
  library is new exposure regardless of plan, so the Pro check alone isn't
  sufficient.

## Billing — `app/billing.py`

Stripe subscription billing for the Pro plan — the only paid product;
there's no client-to-practitioner billing and no per-consult billing. Card
details never touch the app's servers: checkout happens on Stripe's hosted
page (`create_checkout_session`), and everything server-side just reacts to
webhook events (`POST /api/stripe/webhook`, signature-verified):

- `checkout.session.completed` → `core_store.activate_pro()` + stores the
  Stripe customer/subscription id, `stripe_status = "active"`.
- `customer.subscription.updated` → mirrors the new Stripe status onto
  `stripe_status` (this is what flips to `past_due`, which
  `require_pro_practitioner` checks live).
- `customer.subscription.deleted` → `core_store.set_plan(..., "basic")`,
  demoting back to Basic.
- `invoice.payment_failed` → sets `stripe_status = "past_due"` (reads the
  practitioner id from the invoice's `parent.subscription_details.metadata`,
  the current stripe-python API shape for that field).

`GET /api/me/billing-portal` hands a Pro practitioner a Stripe-hosted
billing-portal URL to manage/cancel their own subscription.

## Admin accounts and roles

`admins.role` is `admin` or `superadmin` (`core_store.ADMIN_ROLES`).
Superadmin-only actions (`auth.require_superadmin`, also a live DB check,
not a cached cookie claim):

- Create a new admin (`POST /api/superadmin/admins`).
- Change an admin's role (`PUT /api/superadmin/admins/{id}/role`) — refuses
  to demote the last active superadmin (`_active_superadmin_count` check,
  raises a 400 rather than allowing a self-lockout).
- Suspend/reactivate an admin (`POST /api/superadmin/admins/{id}/suspend|reactivate`)
  — same last-active-superadmin guardrail on suspend.
- Link/unlink an admin to an existing practitioner profile (see above).

All of these are wired into the Admins tab of `/admin/users` (gated
client-side on `isSuperadmin` so a plain admin sees the data read-only
instead of buttons that would 403). A plain `admin` can still view this tab
and the Practitioners tab, approve/reject/suspend practitioners, and manage
plan/upload-permission toggles — those are `require_admin`, not
`require_superadmin`.

## Practitioner profile fields and self-service toggles

`update_practitioner_profile()` allows self-service updates to: `name`,
`bio`, `specialties`, `languages`, `years_experience`,
`consultation_price_cents`, `photo_path`, `logo_path`,
`accepting_new_clients`, `turbo_mode_enabled`. Of these, three are
behavior-affecting toggles rather than plain display fields:

- **`accepting_new_clients`** — opt-in; a practitioner must explicitly flip
  this before the public directory or landing page highlights them as
  taking new clients. Defaults `false`; nobody is auto-listed. Surfaced on
  the practitioner's own profile page.
- **`turbo_mode_enabled`** — opt-in gate for the "Turbo (risky)" retrieval
  mode in Consult (`app/reasoning/turbo.py`: answers from general knowledge
  first, verifies against the library afterward, instead of grounding
  before answering). Enabling it only unlocks the option as selectable per
  consult turn — it does not change default consult behavior. Toggled on
  the practitioner's profile page.
- **`can_upload_library`** — *not* self-service: an admin/superadmin grants
  this per practitioner (`POST /api/admin/practitioners/{id}/can-upload-library`,
  `set_can_upload_library`), surfaced as a toggle on the Practitioners tab of
  `/admin/users`. Lets that specific Pro practitioner write to the shared
  knowledge library (beyond the automatic-private-upload path every Pro
  practitioner already has via `v6.10`'s per-practitioner-private ingest).

`logo_path` (a practitioner's own letterhead logo, shown atop clinician
notes/Client Reports they produce) and `photo_path` (public directory
photo) are plain profile fields with no gating logic of their own.

## Technical Specs

- **Session**: `itsdangerous.URLSafeTimedSerializer` (`app/auth.py`),
  salt `"fhc-session"`, cookie name `fhc_session`, max age
  `_MAX_AGE = 60 * 60 * 12` (12h). No server-side session store — any
  process verifies a cookie against the shared `cfg.session_secret`
  alone. Not FastAPI middleware: every protected route opts in
  individually via `Depends(require_admin|require_practitioner|
  require_pro_practitioner|require_superadmin)`.
- **Password hashing**: `bcrypt` (`hash_password`/`verify_password`),
  default `bcrypt.gensalt()` cost.
- **Login flow** (`POST /api/auth/login`): tries admin, then
  practitioner, in that order, by email — see
  [api-specs.md](api-specs.md)'s Auth & Sessions section for the route's
  full wire shape. Rate-limited in-memory (`_failed_logins`, a plain
  dict — no persistence across a restart, acceptable since this is a
  single process).
- **Live status re-checks**: `require_admin`/`require_practitioner`/
  `require_pro_practitioner` re-query the account's current status from
  Postgres on every request rather than trusting the cookie's cached
  claim — a suspension/demotion takes effect on the very next request,
  not after the existing 12h cookie expires.
- **Admin-as-practitioner provisioning**: `_admin_session_or_none()` +
  `vault.ensure_schema(admin_id)` + `core_store.
  get_or_create_admin_practitioner_profile()`, guarded by a per-admin
  `Lock` (`_admin_vault_locks`) against a real concurrency bug —
  Postgres's `CREATE SCHEMA IF NOT EXISTS` isn't safe under true
  concurrent execution (two threads can both pass the existence check,
  then race to create it).
- **Billing webhooks** (`app/billing.py`): `POST /api/stripe/webhook`,
  signature-verified, reacting to `checkout.session.completed`/
  `customer.subscription.updated`/`customer.subscription.deleted`/
  `invoice.payment_failed`. Card details never touch this app's
  servers — checkout happens on Stripe's hosted page.

## Functional Requirements

- A client must never be able to authenticate — `client_directory`'s
  `password_hash`-shaped data may exist structurally from the intake
  path, but no code path reads it for login; the only client-facing
  access is the no-login `/intake/[token]` link.
- An email must be locked out after `_MAX_LOGIN_ATTEMPTS` (5) failed
  login attempts within `_LOGIN_LOCKOUT_SECONDS` (15 minutes), returning
  429 on further attempts until the window elapses.
- A `suspended` practitioner must be rejected at login itself (`login()`'s
  `status != "suspended"` guard), not merely blocked from later routes.
- A `pending`/`rejected` practitioner must still be able to log in (to
  see their own application status) but must be blocked from every
  `require_pro_practitioner` route and from `POST /api/me/upgrade` —
  `billing.py`'s upgrade handler explicitly requires `status ==
  "approved"` before Stripe checkout, independent of the `require_pro_
  practitioner` gate.
- A Pro practitioner whose `stripe_status` is `past_due` or `blocked`
  must lose access to every `require_pro_practitioner` route
  immediately, not just at the next renewal attempt — this check runs
  on every request, not just at login.
- Demoting the last active superadmin must be refused (400), both via
  role change and via suspend — `_active_superadmin_count` is checked
  before either action completes, preventing a self-lockout with no
  remaining superadmin.
- `can_upload_library` must only be settable by an admin/superadmin
  (`POST /api/admin/practitioners/{id}/can-upload-library`) — never
  self-service, unlike every other practitioner profile toggle.

## Non-Functional Requirements

- **Session lifetime**: 12 hours, fixed (`_MAX_AGE`), not sliding/
  refreshed on activity — a practitioner mid-shift past 12h must log in
  again.
- **Brute-force resistance**: 5 failed attempts per email / 15-minute
  lockout window, in-memory (`_failed_logins`) — resets on process
  restart; acceptable for a single-process deployment, would need an
  external store (Redis, Postgres) to survive a restart or to work
  across multiple processes if this app is ever scaled out.
- **Privilege-check freshness**: admin/practitioner status and plan
  checks hit Postgres live on every request rather than trusting the
  session cookie — correctness (immediate effect of a suspension)
  traded for one extra DB round-trip per protected request, not cached.
- **Data isolation (security)**: enforced by Postgres schema separation,
  not application-level filtering — see
  [architecture.md](architecture.md)'s Non-Functional Requirements for
  the full reasoning (this file only covers account/session mechanics,
  not the vault isolation model itself).
- **Payment data**: card details never reach this app's servers at all —
  Stripe's hosted checkout page handles that surface entirely; this
  reduces PCI scope to "receive signed webhooks," not "handle card data."

## Data Model

All in the Postgres `public` schema (`app/core_store.py`).

**`admins`**
| column | type |
|---|---|
| `id` | TEXT PRIMARY KEY |
| `email` | TEXT NOT NULL UNIQUE |
| `password_hash` | TEXT NOT NULL |
| `name` | TEXT NOT NULL |
| `role` | TEXT NOT NULL DEFAULT 'admin' — `admin`\|`superadmin` |
| `is_active` | BOOLEAN NOT NULL DEFAULT TRUE |
| `created_at` | TEXT NOT NULL |
| `tour_completed` | BOOLEAN NOT NULL DEFAULT FALSE |
| `linked_practitioner_id` | TEXT REFERENCES practitioners(id) |

**`practitioners`**
| column | type |
|---|---|
| `id` | TEXT PRIMARY KEY |
| `email` | TEXT NOT NULL UNIQUE |
| `password_hash` | TEXT NOT NULL |
| `name` | TEXT NOT NULL |
| `status` | TEXT NOT NULL DEFAULT 'pending' — `pending`\|`approved`\|`rejected`\|`suspended` |
| `plan` | TEXT NOT NULL DEFAULT 'basic' — `basic`\|`pro` |
| `photo_path` | TEXT |
| `bio` | TEXT NOT NULL DEFAULT '' |
| `specialties_json` | TEXT NOT NULL DEFAULT '[]' |
| `languages_json` | TEXT NOT NULL DEFAULT '[]' |
| `years_experience` | INTEGER NOT NULL DEFAULT 0 |
| `consultation_price_cents` | INTEGER NOT NULL DEFAULT 0 |
| `anthropic_api_key_encrypted` | TEXT |
| `stripe_customer_id` / `stripe_subscription_id` / `stripe_status` | TEXT |
| `created_at` | TEXT NOT NULL |
| `approved_at` | TEXT |
| `can_upload_library` | BOOLEAN NOT NULL DEFAULT FALSE |
| `tour_completed` | BOOLEAN NOT NULL DEFAULT FALSE |
| `accepting_new_clients` | BOOLEAN NOT NULL DEFAULT FALSE |
| `logo_path` | TEXT |
| `turbo_mode_enabled` | BOOLEAN NOT NULL DEFAULT FALSE |

Indexed on `status` (`practitioners_by_status`).

**`client_directory`** — routing pointer only, no clinical content.
| column | type |
|---|---|
| `email` | TEXT PRIMARY KEY |
| `practitioner_id` | TEXT NOT NULL |
| `client_id` | TEXT NOT NULL |

**`intake_link_directory`** — routing pointer only.
| column | type |
|---|---|
| `token` | TEXT PRIMARY KEY |
| `practitioner_id` | TEXT NOT NULL |

A client's actual records (consult history, lab/condition/medication
entries) live in that practitioner's `vault_<practitioner_id>` schema —
see [client-record.md](client-record.md) — never in `public`.
