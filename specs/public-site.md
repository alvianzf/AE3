# Public marketing site

The `(public)` route group (`web/src/routes/(public)/`) serves everyone
without a session: the marketing homepage, the practitioner directory, legal
pages, and the practitioner sign-up flow. There are **no client accounts of
any kind** — a client's only interaction with the product is the one-time
`/intake/[token]` link (`specs/intake.md`); nothing on the public site signs
a client up for anything. "Sign up" on this site always means a prospective
*practitioner* applying to join the platform.

## Two coexisting visual systems — read this before touching any public page

As of this pass, the public site is **mid-pivot** and genuinely has two
different looks living side by side:

1. **The homepage** (`web/src/routes/(public)/+page.svelte`) and its shared
   nav/footer (`PublicNav.svelte`, `PublicFooter.svelte`) were rebuilt
   per `FHC-HOMEPAGE-SPEC.md` (root, being relocated to `docs/`) into a
   **single-practice** marketing site: navy (`#00004C`) / burgundy
   (`#7A1F3D`) / copper (`#D79351`) palette, Bricolage Grotesque + Figtree
   type, a one-page scroll layout with in-page anchors (`#approach`, `#how`,
   `#programs`, `#about`, `#book`), under the tagline "Personalised
   Perimenopause and Menopause Care." This part of the spec is **fully
   implemented**, not aspirational — verified against the live component
   tree: all of the spec's named sections exist (`#approach`, `#about`,
   `#how`, `#programs`, a testimonials section with explicit bracketed
   placeholder copy, `#book`), the nav/footer no longer link anywhere
   except homepage anchors plus `/privacy` and `/terms`, and the global
   `--pub-*` tokens in `(public)/+layout.svelte` match the spec's palette
   exactly.
2. **The practitioner directory, pricing, and join pages**
   (`/practitioners`, `/pricing`, `/join`) still render the **older**
   "botanical" theme (`LeafField`, `Sprig`, the old multi-practitioner
   marketplace framing) — untouched by the rebuild. They still work as
   routes, they're just no longer linked from the nav or footer. The
   homepage spec itself calls this out explicitly (§8, "Explicitly out of
   scope here"): removing/redirecting `/practitioners`, `/coach/[id]`,
   `/join`, `/account`, `/login` was named a **separate decision requiring
   its own sign-off**, not something the homepage rebuild should do
   unilaterally. That sign-off has not happened — these routes are
   live-but-orphaned, not deleted, not reached from anywhere in the current
   UI.

Practically: a visitor lands on `/` and sees the single-practice navy/
burgundy/copper site with no way to click through to the directory, pricing,
or "become a practitioner" pages — those only exist for someone who already
has the URL (a bookmark, a search result, `sitemap.xml`, `llms.txt` — see
below, which still list some of them).

## Landing page (`/`)

Eleven sections per the homepage spec, all present in
`(public)/+page.svelte`: hero, "Our approach," "What we solve for" (a
burgundy stat panel), "Who we are" (three practitioner portraits + bios),
"Why women choose us," "How to work with us" (numbered steps), "Programs"
(pricing cards), testimonials (placeholder — the three testimonial quotes
are explicit bracketed TODO content per the spec's instruction not to
fabricate real ones), a "Ready to start?" CTA, footer. No booking link or
contact email is wired yet either — both are marked TODO in code, matching
the spec's "don't fabricate" instruction (§5).

## Practitioner directory (`/practitioners` + `/coach/[id]`)

- `/practitioners`: client-side filterable list (free-text query, specialty,
  "only accepting new clients" — `onlyAccepting` filters on
  `p.accepting_new_clients`, the same Profile-page toggle covered in
  `specs/practitioner-portal-ui.md`). Backed by `GET /api/practitioners`
  (`app/main.py`'s `list_practitioners_public`), which only ever returns
  `status == "approved"` practitioners and logs a `profile_view_events` row
  per card rendered (counts toward that practitioner's own
  `practitioner_stats`).
- `/coach/[id]`: the public profile page. Renders name, bio, specialties,
  languages, an "accepting new clients" badge, and — the detail worth
  calling out — **a per-practitioner contact form**
  (`POST /api/practitioners/{id}/contact`, `app/main.py`'s
  `contact_practitioner`). A submission lands in that specific
  practitioner's own `contact_form_submissions` rows (core store,
  `practitioner_id`-scoped) — this is a different inbox from the generic
  `POST /api/contact` site-wide form (which just writes an audit-log line,
  not a per-practitioner-visible row — see `app/main.py`'s `site_contact`
  docstring for why it deliberately doesn't get its own table). The route
  re-checks the practitioner is still `approved` at submit time, specifically
  to guard against a stale prerendered profile page still accepting
  messages for someone since suspended or rejected.
- SEO: both pages use the shared `Seo.svelte` component (title/description/
  canonical/OG/Twitter) plus inline JSON-LD (`Person` schema on `/coach/[id]`
  via `$lib/seo`'s `jsonLdScript` helper).

## Pricing (`/pricing`)

Static page, old-theme, listing Basic vs Pro practitioner membership
features (not dollar amounts — deliberately: the real price lives in Stripe
config, `app/config.py`'s `stripe_price_id_pro`, not hardcoded copy, and the
feature list is checked against what `auth.require_pro_practitioner`
actually gates rather than invented). This is practitioner-membership
pricing, unrelated to the homepage's "Programs" section pricing cards (which
describe the *clinical* program tiers a client would pay for) — two
different pricing concepts on two differently-themed pages.

## Practitioner signup (`/join`)

A long-form application page (old theme): name, email, password, bio,
specialties, languages, years of experience, consultation price, and an
optional photo — submitted as multipart `FormData` (so the photo rides
along) to `POST /api/practitioners`, then redirects to `/join/submitted` on
success. Backend-side, a new practitioner lands in `status = "pending"`
(`core_store.create_practitioner_pending`) for admin review/approval — it
does not immediately produce a working login, matching the directory's own
`status == "approved"` filter.

**Flag for the assembly/engineering pass**: `app/main.py` currently defines
only `GET /api/practitioners` and a `QUERY`-method variant on that path
(lines ~2204–2228) — there is **no `POST /api/practitioners` handler** in
the current backend. The admin-create endpoint's own docstring
(`admin_create_practitioner`, ~line 2496) refers to "public signup (POST
/api/practitioners)" as if it exists, and the frontend
(`web/src/routes/(public)/join/+page.svelte`) does POST there — but no
matching route was found anywhere in `app/main.py` (this is the only file
defining routes; there's no router split). As it stands, submitting the
`/join` form would 405. This may be a real regression worth a live check
before calling the signup flow "working" in any assembled doc — I did not
find a renamed or relocated handler anywhere else in `app/`.

## No client accounts

Stated plainly since multiple old specs and even a `/terms` section used to
imply otherwise (see `specs/intake.md`'s "Known gaps" — the ToS wording has
since been corrected): there is no client signup, login, or account
anywhere in this codebase. `client_directory` (`app/core_store.py`) is a
routing pointer only (email → which practitioner's vault schema), not an
auth table a client ever presents credentials against.

## SEO / GEO

- **Per-page meta**: `web/src/lib/components/Seo.svelte` — one shared
  component supplying title, meta description, canonical link, Open Graph
  (`og:type`, `og:site_name` = "Functional Health Collaborative",
  `og:title/description/url/image`), and Twitter card tags. Takes a
  `noindex` prop for pages that exist and are linkable but shouldn't be
  indexed (login, account, signup confirmation).
- **JSON-LD**: inline per-page via `$lib/seo`'s `jsonLdScript` — currently a
  `Person` schema on `/coach/[id]`.
- **`sitemap.xml`** (`web/src/routes/sitemap.xml/+server.ts`): prerendered
  at build time (adapter-static has no runtime server to answer this
  dynamically — same staleness window the prerendered directory listing
  already accepts). Lists `/`, `/practitioners`, `/join`, `/login`, plus one
  entry per approved practitioner's `/coach/{id}`, fetched from the live API
  *at build time*. Note it still lists `/practitioners` and `/join` even
  though nothing currently links to them from the UI (see the pivot section
  above) — intentional or not, that's the state today.
- **`robots.txt`** (`web/static/robots.txt`): allows everything by default,
  plus explicit (redundant but convention-following) allow lines for named
  AI crawlers — GPTBot, ChatGPT-User, ClaudeBot, Claude-User, anthropic-ai,
  PerplexityBot, Google-Extended, CCBot (the GEO work `specs/v6.7` describes).
  It references two sitemaps, `sitemap.xml` and `sitemap_index.xml` — only
  the first actually exists as a route; `sitemap_index.xml` is a dangling
  reference with no handler, worth fixing or removing.
- **`llms.txt`** (`web/static/llms.txt`): a plain-text crawler/assistant
  briefing. Notably, its own self-description — "a 100% online telehealth
  practice... for women in perimenopause and menopause," a small team of
  *named* practitioners, three fixed programs — matches the **new,
  single-practice homepage**, not the still-live multi-practitioner
  marketplace (`/practitioners` directory, open practitioner signup). It
  also lists `/practitioners` and `/pricing` under "Key pages" — pages the
  in-app nav no longer links to. Whoever maintains this file going forward
  should treat it as already having been updated for the pivot (ahead of
  where the rest of the orphaned marketplace routes stand), not as stale.

## Flags for the final assembly pass

1. **`POST /api/practitioners` appears to be missing** (see "Practitioner
   signup" above) — the one finding in this file I'd call a likely real
   bug rather than a doc-vs-code mismatch. Worth a quick live/test check
   before any assembled doc states practitioner signup "works."
2. **The pivot left two visual systems and a set of orphaned-but-live
   routes** (`/practitioners`, `/coach/[id]`, `/pricing`, `/join`,
   presumably `/login`/`/account` too). This is a deliberate, acknowledged
   in-progress state per `FHC-HOMEPAGE-SPEC.md` §8, not a bug — but any
   consolidated spec describing "the public site" as one coherent thing
   should make the split explicit rather than silently describing only the
   new homepage or only the old marketplace pages.
3. `sitemap.xml` and `llms.txt` both still reference orphaned marketplace
   pages as if they were primary — low-priority copy cleanup, not a
   functional bug.
