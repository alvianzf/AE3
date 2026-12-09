# Practitioner portal — UI shell and navigation

This file covers the practitioner-facing chrome: the Rail, Command Palette,
onboarding Tour, the `.portal` token system, and the dashboard. It does
**not** cover the Record tab's own data model (`specs/client-record.md`) or
the Consult page's retrieval mechanics (`specs/retrieval-and-consult.md`) —
only the shell those pages render inside of.

## The `.portal` token system (`web/src/app.css`)

The public marketing site uses a glassmorphism look by default
(`:root { --panel: rgba(255,255,255,.72); --panel-2: rgba(255,255,255,.5); }`
plus `--glass-blur`). Every authenticated surface (client/practitioner/admin)
instead wraps its content in `.portal.portal-<role>`, which overrides
`--panel`/`--panel-2` to **solid** colors (`#ffffff` / `#f9f8f4`) and zeroes
out shadows (`--shadow: 0 0 #0000` — a literal invisible layer, not `none`,
since several tokens splice it into a comma-joined `box-shadow` list where
the bare keyword isn't valid mid-list). One shared FHC palette (navy/
burgundy/copper) is defined once on `.portal`; `.portal-client`,
`.portal-practitioner`, `.portal-admin` differ only in the rail's background
depth for at-a-glance wayfinding, not a different brand per role.

**Scoping bug, fixed 2026-11-27**: `.portal.portal-practitioner` must wrap
*everything* rendered by the practitioner layout, not just the app-shell.
`CommandPalette`, `Tour`, and `AskLibraryModal` used to be mounted as
siblings after the shell's closing tag — outside the element carrying
`.portal` — so they fell back to `:root`'s public-site glassmorphism tokens
and rendered semi-transparent instead of solid. The fix (see
`web/src/routes/(practitioner)/practitioner/+layout.svelte`) is structural:
all three now live inside the single `<div class="portal portal-practitioner">`
wrapper alongside `<main class="portal-main">`. Any new top-level modal/
overlay component added to a portal layout needs to go inside that same
wrapper, or it silently regresses the same way.

**Radius tokens, corrected 2026-12-01**: the portal redesign had bumped
`--r-lg`/`--tile-r`/`--table-r` to 22px (landing-page scale, to read as
the same product as the public site) and `--sheet-radius` to 28px —
found live, too round for cards/panels actually holding content, which
visibly clipped at the corners. Settled at 16px (`--r-lg`, `--tile-r`,
`--table-r`) and 20px (`--sheet-radius`) — softer than the old flat
10/16px system but short of the landing page's full curve. `--r`
(12px) is unchanged.

## The Rail (`web/src/lib/components/Rail.svelte`)

One component serves both the desktop sidebar and the mobile nav, switched
entirely by CSS (`@media (max-width: 760px)` hides `.rail` and shows a
separate `<nav class="mobile-bottom-bar">`), not by any JS branching — the
same `items` prop drives both.

- **Desktop**: a fixed-width (`--rail-w`, 15rem) sticky sidebar, collapsible
  to a `4.25rem` icon-only rail via `.rail-collapse-btn` (persisted in
  `localStorage` under `fhc_rail_collapsed`). Falling-
  leaves motif (`LeafField`) behind the content as a brand requirement
  carried over from v13. Each `NavItem` is `{href, label, icon, locked?,
  badge?, primary?}`; `locked` renders a small "Pro" pill next to the label
  for a Basic-plan practitioner on a Pro-gated route (computed in the
  layout: `PRO_HREFS.has(it.href) && !isPro`, where `PRO_HREFS` comes from
  `$lib/proFeatures`) — the link itself still navigates (it's not disabled),
  it's just an indicator; the real gate is server-side
  (`auth.require_pro_practitioner`).
- **Mobile**: a bottom bar showing only `primaryItems` (items flagged
  `primary: true`, max 3 — falls back to the first 3 of `items` if none are
  flagged) plus a burger button. The burger opens a slide-in drawer
  (`.mobile-drawer-root`) with the full item list, a user-identity card, the
  search trigger, and sign-out. The drawer auto-closes on an actual route
  change (an `$effect` watching `page.url.pathname`, not on every reactive
  update) and sets `main.inert = true` on `.portal-main` while open.
- `isActive(href)` does prefix matching but excludes a shorter href when a
  longer sibling also matches the current path (e.g. `/practitioner` isn't
  "active" once you're on `/practitioner/clients`), fixing a historical bug
  where the Library nav item showed active on every page.

### Nav items (practitioner layout)

Defined in `+layout.svelte`, not in `Rail.svelte` itself — the Rail is
generic, each portal layout supplies its own list:

```
Home, Consult*, Clients*, Library weights, Intake, Profile, [Upgrade if Basic]
```
(`*` = primary/mobile-bottom-bar item)

**Contacts is intentionally not in this list.** The route and page
(`/practitioner/contacts`) still work — it's just unlinked. This was a
deliberate removal (2026-11-26), not an unfinished feature: there's no email
client wired up yet to act on a contact-form submission, so surfacing the
nav item and the dashboard's "New contacts" tile both felt like dead ends.
Both were pulled together (see the dashboard's `tiles` comment in
`+page.svelte`). Reaching `/practitioner/contacts` directly still shows
whatever submissions exist.

## Command Palette (`web/src/lib/components/CommandPalette.svelte`)

⌘K / Ctrl+K, wired at the layout level (`onWindowKeydown` in
`+layout.svelte`), so it's available from every practitioner page, not
per-page. v1 scope is navigation only — fuzzy-filters a flat `CommandItem`
list (`{label, href, icon?, group?}`) and `goto()`s on select; no "trigger
this page's own action" yet. The item list is the nav items (grouped "Pro"
vs "Practitioner" by lock state) plus a lazily-loaded client index
(`searchExtra`, fetched from `/me/clients` only on first palette open, gated
on `isPro` — a Basic practitioner has no clients to search). Built on a
native `<dialog>` (`showModal()`), the same pattern `Dialog.svelte` uses;
explicitly deliberate that it avoids the `popover` attribute `Menu.svelte`
moved away from after a live reliability report. Selection index clamps at
the list ends rather than wrapping (a deliberate choice, matching
Spotlight/VS Code).

## Onboarding Tour (`web/src/lib/components/Tour.svelte`)

A spotlight overlay: dims the page, cuts a highlighted rectangle out of the
dim layer around one CSS-selector-matched element at a time, shows a
callout with Next/Skip. Re-measures the target's `getBoundingClientRect()`
on every step change and on resize/scroll (capture-phase, since a scrollable
container like the admin Library grid or Consult's chat thread doesn't
bubble scroll events to `window`). Finishing or skipping posts
`/api/auth/tour-completed` so it doesn't replay on next login, any device.

**Branches by plan**, defined in `+layout.svelte` as `PRO_TOUR_STEPS` vs
`BASIC_TOUR_STEPS` (picked via `isPro ? PRO_TOUR_STEPS : BASIC_TOUR_STEPS`):
a Pro practitioner's tour points at search, Consult, and Clients; a Basic
practitioner's points at search, Profile, and Upgrade — explicitly chosen
because the earlier single tour pointed Basic practitioners at Consult/
Clients, both locked for them, and never mentioned Upgrade at all.
`tourActive` is seeded from `!data.session?.tour_completed`.

## Dashboard (`web/src/routes/(practitioner)/practitioner/+page.svelte`)

- Header greeting branches on `isFirstVisit` (`!data.session?.tour_completed`
  — reused as a free proxy rather than adding a new field) to avoid "Welcome
  back" on a genuine first visit.
- **Onboarding checklist** (`showChecklist`): shown only for a Pro
  practitioner with incomplete steps — "Add your first client," "Ask your
  first question in Consult" — each a derived boolean off real data
  (`clients.length`, `recentSessions.length`), not a stored flag.
  Not shown to Basic (nothing in the checklist is reachable on Basic).
- **Stat tiles**: Consults logged, Active clients, Unviewed intake (`tone:
  'warn'` when > 0, links into Clients). The former "New contacts" tile was
  removed alongside the Contacts nav item for the reason above.
- **Recent consults** list (top 5 of `recentSessions`) and a **Clinical
  tools** grid of shortcut cards (Consult, Client Vaults, Intake, Library
  Weights) — both Pro-only sections (`{#if isPro}`); a Basic practitioner
  sees only the header CTA ("Upgrade to Pro" / "Open profile") and the stat
  tiles.
- Embeds `AskLibraryPanel` inline (Pro only) — the same shared
  `askLibrary` store (`$lib/stores/askLibrary.svelte.ts`) the Rail's global
  "Ask the Library" button and `AskLibraryModal` all drive, so the
  conversation is identical regardless of where it was opened from.

## Profile page self-service toggles

`web/src/routes/(practitioner)/practitioner/profile/+page.svelte` exposes
two practitioner-settable booleans directly, backed by
`core_store.practitioners` columns:

- **Accepting new clients** (`accepting_new_clients`) — opts the
  practitioner into the public directory/landing-page "taking new clients"
  highlight (see `specs/public-site.md`). Defaults false; never auto-listed.
- **Turbo mode (risky)** (`turbo_mode_enabled`) — unlocks "Turbo (risky)" as
  a selectable Consult retrieval mode (`app/reasoning/turbo.py`: answers
  from general knowledge first, verifies against the library afterward,
  rather than the default verify-before-answer order). Toggling this only
  unlocks the *option* in Consult; it doesn't change default behavior.

Both render through a shared `Toggle` component and submit as a plain form
(`form.set('accepting_new_clients', ...)`, etc.) — no optimistic local
mutation beyond the toggle's own bound state.

## Technical Specs

Pure frontend chrome — no backend routes of its own beyond the two
plain profile-toggle fields covered below (see
[api-specs.md](api-specs.md)'s Practitioner — Profile section for
`PUT /api/me/profile`'s full shape).

- `web/src/routes/(practitioner)/practitioner/+layout.svelte` — the
  shell: mounts `Rail`, `CommandPalette`, `Tour`, `AskLibraryModal`
  inside the single `.portal.portal-practitioner` wrapper; owns
  `onWindowKeydown` (⌘K/Ctrl+K), `PRO_TOUR_STEPS`/`BASIC_TOUR_STEPS`
  selection, and the nav item list passed into `Rail`.
- `web/src/lib/components/Rail.svelte` — one component, CSS-switched
  between desktop sidebar (with `.rail.collapsed` `4.25rem` icon-only mode)
  and mobile bottom bar/drawer; generic across all three portals, takes its
  item list as a prop.
- `web/src/routes/(practitioner)/practitioner/consult/+page.svelte` — 3-pane
  Consult workspace (`.chat-shell`) with `.chat-main { overflow: hidden }`
  containment, wrapping `.composer-row` controls, `focusMode` for the Drafts
  pane, and a collapsible Clients/History sidebar (`.sidebar-collapse-btn`,
  persisted in `localStorage` as `fhc_consult_sidebar_collapsed`, expanding
  the chat and Drafts panes to `minmax(0, 1fr) minmax(0, 480px)`).
- `web/src/lib/components/CommandPalette.svelte` — native `<dialog>`
  (`showModal()`), fuzzy-filters a flat in-memory `CommandItem` list
  plus a lazily-fetched client index (`GET /me/clients`, first open
  only, Pro-gated).
- `web/src/lib/components/Tour.svelte` — DOM-measurement-driven
  spotlight overlay (`getBoundingClientRect()` per step, re-measured on
  resize/scroll in capture phase); completion posts
  `POST /api/auth/tour-completed`.
- `web/src/routes/(practitioner)/practitioner/+page.svelte` — the
  dashboard; reads `recentSessions`/`clients` already loaded by the
  layout's data function, derives every stat tile/checklist item from
  that rather than its own fetch.
- `web/src/app.css` — the `.portal`/`.portal-<role>` token system
  shared across all three authenticated portals (client/practitioner/
  admin), not practitioner-specific itself.

## Functional Requirements

- Every top-level modal/overlay mounted under a portal layout
  (`CommandPalette`, `Tour`, `AskLibraryModal`, and any future one)
  must render inside the `.portal.portal-practitioner` wrapper, never
  as a layout-level sibling after its closing tag — otherwise it falls
  back to the public site's glassmorphism tokens instead of the
  portal's solid ones.
- The Rail must compute `locked` (the "Pro" pill) from `PRO_HREFS` +
  `isPro` for display only — a locked nav item still navigates on
  click; the actual access gate is server-side
  (`auth.require_pro_practitioner`), never enforced by hiding or
  disabling the link.
- `isActive(href)` must not mark a shorter href active when a longer
  sibling route also matches the current path (prefix-matching with
  longest-match-wins, not first-match).
- The onboarding Tour must select `PRO_TOUR_STEPS` or
  `BASIC_TOUR_STEPS` based on the practitioner's actual plan, never
  point a Basic practitioner at a Pro-locked target (Consult/Clients).
- Completing or skipping the Tour must persist
  (`tour_completed` on the session/practitioner record) so it never
  replays on a later login, from any device.
- The dashboard's Pro-only sections (Recent consults, Clinical tools
  grid, onboarding checklist, embedded `AskLibraryPanel`) must not
  render for a Basic-plan practitioner; a Basic practitioner sees only
  the header CTA and stat tiles.
- Toggling `turbo_mode_enabled` off must take effect on the
  practitioner's very next Consult question — the retrieval-mode
  option it unlocks is gated fresh per request, not cached on a
  session (see `specs/retrieval-and-consult.md` for the gate itself).

## Non-Functional Requirements

- **No backend data model of its own** (see Data Model below) — every
  piece of state this domain renders is either pure client-side UI
  state or a thin read of fields owned by another domain
  (`core_store.practitioners`, session data). This file documents the
  *rendering* of that state, not its storage.
- **Mobile layout is CSS-only, not a separate code path** — the
  `@media (max-width: 760px)` breakpoint switches `Rail`'s presentation
  with the same `items` prop and the same underlying component; there
  is no JS branch that could drift the desktop and mobile item lists
  out of sync.
- **Tour re-measurement must survive scroll containers that don't
  bubble to `window`** — resize/scroll listeners are capture-phase
  specifically so a scrollable grid (admin Library) or chat thread
  (Consult) still triggers re-measurement; a bubble-phase listener
  would silently miss those and leave the spotlight rectangle
  misaligned.
- **Command Palette's client index is Pro-gated and lazy** — fetched
  once, on first open, never on every keystroke or on page load for a
  practitioner who never opens the palette; a Basic practitioner (no
  clients to search) never triggers that fetch at all.

## Data Model

No database tables of its own. Reads/writes exactly two existing
columns on `core_store.practitioners` (owned and fully specified in
`specs/auth-and-accounts.md`'s Data Model):

- `accepting_new_clients` (BOOLEAN) — public-directory opt-in, consumed
  by `specs/public-site.md`'s practitioner directory, not by anything
  in this file beyond rendering the toggle.
- `turbo_mode_enabled` (BOOLEAN) — unlocks the Turbo retrieval-mode
  option in Consult; the mode itself (`app/reasoning/turbo.py`) is
  documented in `specs/retrieval-and-consult.md`, not here.

Everything else this domain renders (nav state, tour progress within a
session, command-palette results, dashboard stat derivations) is
either ephemeral client-side state or a read of another domain's own
rows (`recentSessions`, `clients`) — nothing here is written back to
the database from this file's own code.

## Known-recent changes worth flagging for assembly

- The Overview/Intake-links tab merge on the client detail page (covered in
  `specs/intake.md`) and the Contacts nav removal both landed the same day
  (2026-11-26) — if another domain file also describes the client-detail
  tab structure, make sure it agrees on "3 tabs: Overview, Record, Sessions."
- The `.portal` scoping fix (2026-11-27) is recent enough that it's worth
  double-checking no *other* top-level overlay component (anything mounted
  directly under a `+layout.svelte`, not nested inside a page) was added
  after that fix without going inside the `.portal` wrapper.
