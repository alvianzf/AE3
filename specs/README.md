# Specs

`specs/` describes how this system is built and why, organized by domain —
one file per part of the system, each a living description of its CURRENT
state. Not versioned snapshots, not a history of changes: just "how does
this work right now," for someone picking up the codebase cold.

## The rule: every real change updates both of these

1. **Edit the relevant domain file in place** so it describes the new
   current behavior. Rewrite or delete whatever it said before — don't
   leave the old description standing next to the new one, and don't
   create a new copy or a new versioned folder. There is exactly one
   current description of any given domain, always.
2. **Add a dated entry to [`CHANGELOG.md`](CHANGELOG.md)** saying what
   changed, why, and which domain file(s) were touched. This is where
   "found live," "fixed because," before/after reasoning, and anything
   else narrative belongs — never in the domain file itself.

If you change behavior and only do one of these, the job isn't finished.
A domain file that's gone stale is worse than no domain file — it actively
misleads the next person who reads it.

## When to create a new domain file vs. edit an existing one

- A genuinely new, structurally separate part of the system — its own data
  model, its own route/page, its own distinct concern — gets its own file.
- Everything else (a change, an addition, a fix, a new feature within an
  existing domain) edits that domain's existing file. Resist spinning up a
  new file per feature or per work session — that's exactly how the old
  per-version sprawl (16 version folders, 100+ numbered docs) happened,
  and why this reorg exists.

## What every domain file must cover

A domain file is not just a product/behavior description. Each one must
contain these sections (skip a section only if it's genuinely empty for
that domain — e.g. a UI-only domain with no database rows of its own
says so in one line rather than omitting Data Model silently):

1. **Overview** — what this domain is, in product terms. The existing
   prose-style descriptions already in these files belong here.
2. **Technical Specs** — the real architecture: modules/files involved,
   control flow, external services called, how pieces wire together.
   Reference real file paths and function names, not generic prose.
3. **Functional Requirements** — what the system must do, as discrete,
   checkable statements (not a feature list restated as prose). Each
   one should be falsifiable against the actual code.
4. **Non-Functional Requirements** — performance, scalability,
   reliability, security/privacy, and any other quality attribute that
   actually applies to this domain, with real numbers where they exist
   (measured latencies, limits, timeouts) rather than vague adjectives.
5. **Data Model** — every Postgres table and/or Neo4j node/relationship
   shape this domain owns or reads, with column/property names and
   types, not just "see the code."

Plus one domain file that's structurally different from the rest:

- [api-specs.md](api-specs.md) — every HTTP endpoint across the app
  (admin/practitioner/client portals, public site, no-login intake),
  organized by area: method, path, auth requirement, request/response
  shape, error codes. This is the one domain file organized around the
  *interface* rather than a product area — other domain files should
  link here instead of re-describing a route's wire shape inline.

## Keep domain files honest

- Ground truth is the code, not the doc. If a domain file and the actual
  implementation disagree, the doc is wrong — fix it in the same change
  that touches the code, not as a separate later cleanup.
- No "we used to do X, now we do Y" narrative inside a domain file — that
  belongs in the changelog. A domain file should read as if it were
  written fresh today, because as far as its own content goes, it was.
- Reference real file paths, function/table names, and data shapes so
  this stays a usable map, not prose generic enough to describe any app.
- Keep it concise and genuinely useful, not exhaustive — cover the real
  architecture, data model, and non-obvious design decisions; skip
  anything a reader could get faster by just opening the file.

## What doesn't belong here

Research notes, UX audits, user-journey findings, and reference manuals
for end users go in [`docs/`](../docs/) instead. `specs/` is strictly "how
the system is built and why" — not "findings about it" or "how to use
it."

---

## Domain index

- [architecture.md](architecture.md) — overall system shape: the three portals, Postgres/Neo4j/pgvector and why all three exist, LLM provider/model-role routing.
- [api-specs.md](api-specs.md) — every HTTP endpoint across the app, organized by portal/domain: method, path, auth requirement, request/response shape, error codes. Cross-cutting — other domain files link here instead of restating a route's wire shape.
- [auth-and-accounts.md](auth-and-accounts.md) — the three roles (admin/practitioner/client) and how each does or doesn't authenticate, sessions, Basic/Pro plans and billing, practitioner approval workflow, self-service profile toggles.
- [admin-portal.md](admin-portal.md) — the Library Studio, user/practitioner/client management, Settings, audit log.
- [ingestion.md](ingestion.md) — how a document gets into the system: the three upload paths, chunking/embedding/KG extraction, domain-mindful classification, staged review queue, grading policy, privacy.
- [knowledge-library.md](knowledge-library.md) — the admin Library Studio's organization model (folders/tags/categories, graph view) and the practitioner-facing per-source weighting/scoping side.
- [retrieval-and-consult.md](retrieval-and-consult.md) — the core of the app: deep research vs. general lookup, the Reasoner/Checker anti-fabrication pipeline, Turbo mode, shadow-mode agentic retrieval, Ask the Library, citation rendering.
- [client-record.md](client-record.md) — `record_entries`, AI document understanding, living clinical state/lab trends, the unified Record tab, the Consult Draft Editor and session documents.
- [intake.md](intake.md) — questionnaires, intake links, the no-login `/intake/[token]` page, the two-stage submit flow.
- [practitioner-portal-ui.md](practitioner-portal-ui.md) — the practitioner UI shell: Rail, Command Palette, Tour, the `.portal` token system, dashboard, Profile.
- [public-site.md](public-site.md) — the marketing site, practitioner directory, signup, SEO/GEO.

See [`CHANGELOG.md`](CHANGELOG.md) for the full history, including this
reorg's own 2026-11-30 entry (v1 through v16's content merged into the
files above; see that entry for anything a domain file might not have
fully captured).
