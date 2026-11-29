# UX Research Findings — Practitioner/Admin Portal

Scope: pure UX quality (efficiency, clarity, friendliness) across the practitioner and admin portals, independent of the functional bugs already tracked in `user-journey-audit.md` (not duplicated here). Every finding below is grounded in the actual `.svelte` files, with file/line citations.

## Executive summary

The portal's core interaction patterns are consistent and well-built: one shared confirm-Dialog pattern, one DataTable pattern, one omni-search pattern, a genuinely good mobile collapse strategy for Consult. The friction that remains is mostly about **information architecture under growth** (client detail page, questionnaire ordering, client list recency) and a few **first-run moments that don't yet branch by plan** (the onboarding tour, the dashboard's "Welcome back" copy, Upgrade's thin pitch). Nothing found here is a functional bug — these are judgment calls about clarity and efficiency, several of which are genuinely open product decisions rather than things a UX pass can just fix outright.

---

## 1. First-run / onboarding

**Findings:**
- `(practitioner)/practitioner/+page.svelte:38` — the dashboard headline is `firstName ? "Welcome back, Dr. {firstName}" : "Practitioner Overview"` with no first-login check at all. A practitioner's very first session after approval says "Welcome **back**," which reads oddly for a true first visit.
- `(practitioner)/practitioner/+layout.svelte:15-19` — the onboarding `Tour` walks every new practitioner through `.search-trigger`, the Consult nav link, and the Clients nav link — identically for Basic and Pro. For a Basic practitioner, two of the three tour stops point at nav items rendered `locked` (`+layout.svelte:24-25`), so the tour's second and third steps highlight features the practitioner cannot open yet, and never mentions Upgrade.
- `+page.svelte:53-65` — the "Getting started" checklist (`showChecklist`) is gated `isPro && !steps.every(done)` (`+page.svelte:13`) — a Basic practitioner gets no checklist at all, just the one-line "Complete your profile to get started" subhead and two buttons. There's nothing telling them what happens *after* they complete their profile.
- `upgrade/+page.svelte:45-46` — the entire upgrade pitch is one sentence ("Upgrade to Pro to unlock AI-assisted consults, the client vault, and the shared knowledge library") and a single button that goes straight to Stripe checkout. No price is shown anywhere in the app before checkout.

**Recommendations (confident):**
- Track whether `showChecklist`-equivalent state has ever been true for a Basic practitioner too — give Basic its own 1–2 item checklist ("Complete your profile" → "Upgrade when you're ready"), not silence.
- At minimum, state the Pro price on `/practitioner/upgrade` before the CTA — right now a practitioner must click "Upgrade to Pro" and land on an external Stripe page to learn what it costs, which reads as evasive even if unintentional.

## 2. Global navigation & information architecture

**Findings:**
- `Rail.svelte` itself is well-built: a single `NavItem[]` prop drives both desktop rail and the mobile bottom-bar/drawer, `locked` items are visually marked (not hidden), and the admin↔practitioner switcher is a plain link with no session-swap fragility (confirmed via its own comment, `Rail.svelte:119-128`).
- `CommandPalette` (used for ⌘K) renders one flat filtered list with a small trailing `group` label per row (`CommandPalette.svelte:107`) rather than actual grouped sections. With nav items, clients, and (on admin) documents/practitioners/clients/questionnaires all mixed into one list, a practitioner typing a common word (e.g. a client named "Lee" when "Library" is also a nav label) sees ungrouped, unsorted matches with no visual separation between "go to a page" and "open this record."
- Admin's own tour (`(admin)/admin/+layout.svelte:9-13`) still describes the Users page as a place to "manage admin and client accounts" — stale copy: clients hold no account at all now, only a read-only roster.

**Recommendations (confident):**
- Group the command palette's results under real section headers (Pages / Clients / Documents), not just a muted label per row — cheap, and meaningfully faster to scan once a practitioner has more than ~10 clients.
- Fix the admin tour's copy to say "review practitioner applications and browse the client roster" rather than "client accounts."

## 3. Questionnaire builder

**Findings:**
- `questionnaires/+page.svelte:251-293` — the question editor only supports add (bottom) and remove; there is no reorder control (no up/down, no drag handle). Since `theme` free-text groups questions into client-facing sections in encounter order (`intake/[token]/+page.svelte`'s `sections` derivation), fixing a misordered multi-section questionnaire today means deleting and re-adding questions in the right sequence.
- `theme` (`+page.svelte:270`) is a bare text field with no autocomplete against themes already used elsewhere in the same questionnaire — a typo ("General" vs "general") silently creates a second, near-identical section on the client-facing page with no warning.
- There is no way to preview a questionnaire as the client will actually see it (themed sections, repeater table vs. fixed grid, "Other, please specify" pills) before generating a link — a practitioner only finds out what a repeater with `fixed_rows` actually renders like by opening a real generated link.
- The mental model itself is good and clearly explained: the "Who answers this, via a link" selector (`+page.svelte:241-245`) and the inline "Mark one question..." hint for `initial` kind (`:248`) make the initial-vs-followup distinction concrete rather than abstract.

**Recommendations (confident):**
- Add simple ▲▼ move buttons per question row — no drag-and-drop library needed, just swap adjacent array indices.
- Autocomplete the `theme` field against themes already typed elsewhere in the same form (a plain `<datalist>` is enough).

## 4. Consult (3-pane: sessions / chat / document)

**Findings:**
- The 3-pane desktop layout (`consult/+page.svelte:837`, `grid-template-columns: 230px minmax(0,1fr) minmax(0,420px)`) keeps all three panes simultaneously visible on desktop — this is a real, deliberate always-on layout, not a toggle, and it reads as one coherent tool rather than bolted-together features: the citation-click-to-chat-turn interaction, the shared `flashTurn` scroll+highlight, and the Finalize/Download PDF buttons all sit in one visual frame.
- The document pane's fixed `420px` max width is workable for a clinician note's SOAP-style short paragraphs but is noticeably narrow for drafting a longer, multi-section client report with an inserted image — there's no way to temporarily widen or full-screen the document pane while actively writing, only the mobile tab-switch (which doesn't apply at desktop widths).
- `sessions.length > 5` (`consult/+page.svelte:627`) is a sensible, non-intrusive threshold for showing the new session search box — it doesn't clutter the UI for a practitioner with few sessions.
- The "New session" button is correctly disabled with no client selected (`:609`), a small but real detail that prevents an orphaned-session mistake.

**Recommendations (confident):** none further — the layout holds together well at the current scope.

## 5. Client management

**Findings:**
- `clients/+page.svelte:76-80` — the client list table has only Name / Email / Country / Actions columns, sortable by name or email. There is no "last session" or "last contact" signal and no way to sort by recency — for a practitioner with a growing caseload, "who haven't I seen in a while" requires opening each client individually.
- `clients/[id]/+page.svelte` now stacks, in a single scroll: a Questionnaire Response panel, then a two-column rail (Intake Links, Files, Documents, Record-entry form + list), then a full-width Sessions list. For a client with a long history (several sessions, many record entries, multiple documents), this becomes a long page with no in-page navigation (no anchor jump-links, no sticky section nav) — a practitioner has to scroll past everything else to reach, say, the Sessions list at the bottom.
- Within that page, empty states are handled well and consistently (`clients/[id]/+page.svelte:146+`), and the "Summarize" action on a session correctly persists and reloads its result rather than only holding it in transient state (`:107-117`).

**Recommendations (confident):**
- Add a "Last session" or "Last activity" column to the client list, sortable.
- See Open Question #1 below — the client detail page's structure itself is a real open design decision, not something to just patch.

## 6. Admin portal

**Findings:**
- Admin follows the practitioner portal's own conventions well: same `Rail`, same `DataTable`, same `Dialog`-based confirms, same omni-search pattern with a lazy-loaded index (`(admin)/admin/+layout.svelte:29-40`). This consistency is a real strength — an admin who has used the practitioner portal (the common case now, since admin-as-practitioner is the whole model) isn't relearning a second UI language.
- The admin Users page's "Clients" tab (`admin/users/+page.svelte:132+`, `:225`) sits under a page titled "Users" next to "Practitioners" and "Admins" — but clients have no login, no account, and no "user" status to manage; this tab is a read-only cross-practitioner roster. Grouping it under "Users" alongside two tabs that really are account-management tabs is a terminology mismatch left over from before the client portal was removed.
- Admin Settings' AI Agent Team panel (recently given an "Example data" label per the journey-audit fix) is otherwise a dense, well-organized Table/Graph toggle with sensible live polling (`admin/settings/+page.svelte:45-49`).

**Recommendations (confident):** none beyond what's already been fixed; see Open Question #9 for the "Clients" tab framing.

## 7. Cross-cutting

**Terminology:** "Client" is used consistently in practitioner-facing copy and routes; no leftover "patient" language was found outside the already-flagged dead `PATIENT_REPORTED_PREFIX` comment. The admin tour's "client accounts" phrase (section 2) is the one real terminology leftover.

**Loading/empty/error states as experience:** Consistently good — every list checked (clients, questionnaires, intake links, files, documents, sessions, record entries) has specific, non-generic empty copy rather than a blank area, and loading states use a real `Spinner` rather than a layout jump.

**Mobile/narrow viewport:** The Consult 3-pane → tabbed single-pane collapse (`@media (max-width: 980px)`) and the Rail's bottom-bar/drawer pattern (`@media (max-width: 760px)`) are both deliberate, well-built second layouts, not an afterthought squeeze — this is a genuine strength worth protecting in future changes.

**Visual hierarchy / "what do I do next":** Strong on the practitioner dashboard (clear primary CTA, tile grid, recent-consults list) and on Consult (the document pane's status pill + Finalize/Download PDF make document state legible at a glance). Weakest on the client detail page, where six-plus sections of roughly equal visual weight give no signal about which one a practitioner should look at first after a client's intake response or a new file lands.

---

## Open Questions for Product Decisions

These are judgment calls where the wrong default means redoing real work later — flagging rather than picking a direction.

### 1. Should the client detail page stay a single long scroll, or split into tabs/sections?
It currently stacks Questionnaire Response, Intake Links, Files, Documents, Record, and Sessions all on one page (`clients/[id]/+page.svelte`). Options:
- **(a) Keep one scroll, add a sticky in-page nav** (anchor jump-links to each section) — smallest change, keeps everything visible via Ctrl+F/scroll.
- **(b) Split into tabs** (Overview / Intake / Files & Documents / Record / Sessions) — cleaner per-view, but hides content behind clicks and is a bigger layout change.
- **(c) Two-column persistent layout** — a slim always-visible "vitals" summary (latest intake answers + unresolved flags) alongside tabbed detail for everything else.

### 2. Should the Consult document pane stay a fixed 420px column, or become resizable/expandable?
Currently a fixed-width third grid column, always visible on desktop (`consult/+page.svelte:837`). Options:
- **(a) Keep fixed-width, always-on** — simplest, already works for short clinician notes.
- **(b) Add a "focus mode" toggle** that temporarily widens the document pane to most of the screen while actively drafting a longer client report.
- **(c) Make the column resizable** (drag a splitter) — more flexible, more implementation surface.

### 3. Should the onboarding tour branch by plan (Basic vs Pro)?
The current tour (`+layout.svelte:15-19`) points every new practitioner at Consult and Clients, both locked for Basic. Options:
- **(a) Branch the tour** — Basic sees a shorter tour ending at Upgrade; Pro sees the current one.
- **(b) Keep one tour, add a 4th "Upgrade" step** shown to everyone, worded differently depending on plan.
- **(c) Suppress the tour for Basic entirely** until they upgrade, relying on the dashboard's own copy instead.

### 4. Should the dashboard distinguish a true first login from a returning visit?
"Welcome back, Dr. X" shows unconditionally (`+page.svelte:38`) whenever a name is known, including on a practitioner's very first session. Options:
- **(a) Track first-login state**, show distinct first-visit copy ("Welcome, Dr. X — let's get you set up").
- **(b) Leave as-is** — low-stakes, and most practitioners won't consciously notice.
- **(c) Drop the "back" framing entirely**, always say "Welcome, Dr. X" regardless of visit count.

### 5. Should questionnaire questions get reorder controls, and how much?
No reordering exists today beyond delete-and-re-add (`questionnaires/+page.svelte:251-293`). Options:
- **(a) Add simple ▲▼ move buttons** — cheap, no new dependency.
- **(b) Add full drag-and-drop reordering** — better feel, needs a small drag library or hand-rolled pointer logic.
- **(c) Leave as-is** — if practitioners rarely build long multi-section questionnaires in practice, this may not be worth building.

### 6. Should the questionnaire builder offer a "preview as client" view before generating a link?
There's currently no way to see the themed, sectioned client-facing rendering (especially repeater fixed-grid vs. addable-table) without actually generating and opening a real link. Options:
- **(a) Add a full read-only preview modal**, reusing the intake page's own rendering logic.
- **(b) Skip it** — the builder's field-by-field editor may already be clear enough for most practitioners.
- **(c) Preview only the hard-to-picture cases** (repeater/fixed-grid questions specifically), leaving simple text/choice questions un-previewed.

### 7. Should the client list surface recency (last session / last contact)?
Currently sortable only by name or email (`clients/+page.svelte:76`), with no way to see who hasn't been seen in a while. Options:
- **(a) Add a "Last session" column**, sortable, alongside the existing columns.
- **(b) Leave it flat/alphabetical** — reasonable if typical caseloads stay small enough that this doesn't matter.
- **(c) Add a dedicated "Needs follow-up" filter or badge** instead of a plain column, surfacing only clients past some configurable gap.

### 8. Should the Upgrade page show pricing and a feature comparison before checkout?
Right now it's one sentence and a button straight to Stripe (`upgrade/+page.svelte:45-46`), with no price shown in-app. Options:
- **(a) Show the price and a short Basic-vs-Pro feature table** before the CTA.
- **(b) Keep it minimal** — let the Stripe checkout page itself carry pricing, treat this page as a pure launch point.
- **(c) Show just the price**, skip a full comparison table, as a middle ground.

### 9. Should the admin "Clients" tab stay under "Users," move elsewhere, or get reframed?
It's a read-only cross-practitioner client roster sitting in a tab list titled "Users" next to two tabs (Practitioners, Admins) that really are account-management (`admin/users/+page.svelte`). Options:
- **(a) Reframe the copy/labeling** to make clear it's a data roster, not an account list, while keeping its current location.
- **(b) Move it out of "Users"** into a different section (e.g. alongside Library, or its own "Clients" top-level nav item) since it isn't account management at all.
- **(c) Leave it exactly as-is** — admins may already understand the distinction and moving it costs more than it's worth.
