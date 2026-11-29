# UX Implementation Spec

Follows `ux-research-findings.md` — all 9 open questions are now decided. This spec turns each decision into a concrete implementation plan. Nothing has been built yet; this is the plan to review before work starts.

One item (#9, Upgrade pricing) needs one more input from you before it can be built — flagged inline.

---

## 1. Client detail page → split into tabs

**Decision:** Split into tabs (not a single scroll, not a persistent-summary hybrid).

**Reuse:** `web/src/lib/components/Tabs.svelte` already exists (bindable `active`, keyboard arrow nav, ARIA tablist) — no new component needed.

**Tab structure** (`web/src/routes/(practitioner)/practitioner/clients/[id]/+page.svelte`):
- **Overview** — client header (name/email/country/DOB) + the Questionnaire Response panel. This is what a practitioner should see first on opening a client.
- **Intake & Files** — Intake Links section + Files section.
- **Documents** — the Documents list (deep-links into Consult unchanged).
- **Record** — the entry form + entries list.
- **Sessions** — the Sessions list with Summarize actions.

**Mechanics:** Wrap existing section markup in `{#if active === 'overview'}` etc. blocks fed by `<Tabs tabs={...} bind:active>`; no data-loading changes needed since `+page.ts` already fetches everything up front. Each tab's unviewed-intake badge logic (if any is added later) can key off existing fields already loaded (`data.client.has_unviewed_intake`) — tab labels can carry a small badge count the same way `Rail.svelte` items do (`it.badge`), e.g. "Intake & Files" badge count = unviewed intake + new files, "Sessions" badge = none needed.

**Default active tab:** Overview.

---

## 2. Consult document pane → focus-mode toggle

**Decision:** Add a focus-mode toggle (not resizable, not left fixed).

**Mechanics:**
- `DocumentPane.svelte` gets a new bindable prop `focusMode = $bindable(false)`, with a toggle button in `.doc-head` (icon-only, e.g. `expand`/`collapse`, placed before the Finalize button).
- `consult/+page.svelte` passes `bind:focusMode` and applies a class to `.chat-shell` when true: `class:focus-mode={focusMode}`.
- CSS: `.chat-shell.focus-mode { grid-template-columns: 0px 0px minmax(0,1fr); }` (sessions and chat panes collapse to zero width, kept in the DOM — not unmounted — so switching back doesn't reload chat state) or more simply hide sessions+chat via `display:none` on their wrapper elements while in focus mode and give the document pane `width: min(900px, 90vw)` centered.
- Exits focus mode: same toggle button (now showing "Exit focus"), plus `Escape` key while the document editor has focus.
- Mobile (<980px): focus mode is a no-op / hidden control — the existing tab-switch to "doc" pane already gives a document-only view there.

---

## 3. Onboarding tour → branch by plan

**Decision:** Branch the tour (not a shared step, not suppressed for Basic).

**Mechanics** (`web/src/routes/(practitioner)/practitioner/+layout.svelte`):
- Change `tourSteps` from a flat const array to `$derived(isPro ? PRO_TOUR_STEPS : BASIC_TOUR_STEPS)`.
- `BASIC_TOUR_STEPS`: `.search-trigger` (search still works for Basic), then `a[href="/practitioner/profile"]` ("Complete your profile first"), then `a[href="/practitioner/upgrade"]` ("Upgrade when you're ready to start consulting").
- `PRO_TOUR_STEPS`: unchanged (search, Consult, Clients).
- No backend change — `tour_completed` already gates the tour independent of plan.

---

## 4. Admin "Clients" tab → move out of Users

**Decision:** Move it out of Users into its own location (not relabeled in place, not left as-is).

**Mechanics:**
- New route `web/src/routes/(admin)/admin/clients/+page.svelte` (+`+page.ts`), moving the existing Clients-tab table/query logic out of `admin/users/+page.svelte` verbatim (same columns, same data source).
- Remove the "Clients" tab from `admin/users/+page.svelte`'s tab set, leaving Practitioners/Admins — both genuine account-management tabs.
- Add a new nav item in `(admin)/admin/+layout.svelte`'s `items` array: `{ href: '/admin/clients', label: 'Clients', icon: 'users' }`, placed after Library (grouping it with read-only/data-browsing pages rather than account management).
- Any existing deep-links to the old tab (if the admin Users page used a `?tab=clients` query param) get a redirect: `admin/users/+page.ts` 302s `?tab=clients` to `/admin/clients` for one release, then the redirect can be dropped.

---

## 5. Dashboard "Welcome back" copy → track first login

**Decision:** Track first login (not left as-is, not a universal "Welcome" drop).

**Mechanics:** No new backend field needed — `data.session?.tour_completed` already exists and already gates the onboarding Tour (`tourActive = !data.session?.tour_completed`), making it a correct proxy for "has this practitioner been here before." In `(practitioner)/practitioner/+page.svelte`:
```ts
const isFirstVisit = $derived(!data.session?.tour_completed);
```
Headline becomes: `isFirstVisit ? \`Welcome, Dr. {firstName}\` : \`Welcome back, Dr. {firstName}\`` (falls back to the existing "Practitioner Overview" when `firstName` is empty, unchanged).

---

## 6. Questionnaire question reordering → simple ▲▼ buttons

**Decision:** Simple ▲▼ buttons (not drag-and-drop, not left as-is).

**Mechanics:** Apply to **both** the practitioner and admin questionnaire builders (`(practitioner)/practitioner/questionnaires/+page.svelte` and `(admin)/admin/questionnaires/+page.svelte`, which share near-identical question-editor markup). Add two small buttons per question row next to the existing remove (×) button:
```ts
function moveQuestion(key: string, dir: -1 | 1) {
  const i = questions.findIndex((q) => q.key === key);
  const j = i + dir;
  if (j < 0 || j >= questions.length) return;
  const copy = [...questions];
  [copy[i], copy[j]] = [copy[j], copy[i]];
  questions = copy;
}
```
No backend change — `_insert_questionnaire` already assigns `ordinal` by array position at save time (`app/core_store.py`, `for ordinal, q in enumerate(questions)`), so reordering the local array before save is sufficient. ▲ disabled on the first row, ▼ disabled on the last.

---

## 7. Questionnaire builder → full preview modal

**Decision:** Full preview modal (not a hard-cases-only preview, not skipped).

**Mechanics:**
- New `web/src/lib/components/QuestionnairePreview.svelte`, taking `questions: Question[]` (the in-progress, unsaved draft array) and rendering the same themed-section / per-input-type layout the intake page (`web/src/routes/intake/[token]/+page.svelte`) already has — but **read-only**: text/number/date render as disabled inputs with placeholder text ("Client's answer appears here"), choice/multi_choice render the actual pill options (clickable, non-functional, just for visual reference), repeater renders one example row showing the real columns and whether it's a fixed grid (using `fixed_rows`) or an addable table.
- Extract the *section-grouping* logic (`sections = $derived.by(...)` grouping by `theme`) out of the intake page into a shared helper (`web/src/lib/questionnaireSections.ts`) so both the live intake page and this new preview use the exact same grouping, rather than two copies that can drift.
- Trigger: a "Preview" button next to "Save" in both builders' edit dialog, opens the modal with the current in-memory `questions` draft — works even before the questionnaire is saved.

---

## 8. Client list → "Last session" column

**Decision:** Add a sortable "Last session" column (not a needs-follow-up filter, not left flat).

**Mechanics:**
- Backend: `vault.list_clients` (`app/vault.py:290-309`) gets one more subquery column:
  ```sql
  (SELECT max(s.started_at) FROM sessions s WHERE s.client_id = c.id) AS last_session_at
  ```
- Frontend (`(practitioner)/practitioner/clients/+page.svelte`): add `{ key: 'last_session_at', label: 'Last session', sortable: true }` to the `DataTable` columns, render `c.last_session_at?.slice(0, 10) ?? 'Never'` in the row snippet. Default sort stays name (not changed) unless you'd prefer last-session-ascending as the default — not specified, defaulting to "no change to default sort" unless you say otherwise.

---

## 9. Upgrade page → price + feature comparison table

**Decision:** Show a feature comparison table now; use a placeholder in place of the real price rather than either hardcoding a guessed number or building the live-Stripe-fetch endpoint yet. The Pro plan's actual price isn't in the codebase anywhere — it only exists as an opaque Stripe Price ID (`cfg.stripe_price_id_pro` in `app/billing.py:23`) with no amount recorded in the app, so no real figure is invented here.

**Mechanics:**
- `(practitioner)/practitioner/upgrade/+page.svelte` gets a feature-comparison table above the existing CTA button: rows for Consult (AI-assisted), Client vault, Knowledge library weighting, Questionnaires — Basic column all ✕, Pro column all ✓. The table's rows are generated from the same `locked` gating already defined in `+layout.svelte`'s nav `items` array, not a separately hand-maintained list, so the two can't drift apart.
- Where the price would go, show a placeholder (e.g. "Pricing shown at checkout") instead of a dollar figure, with a short code comment marking it as a stand-in: `<!-- TODO: replace with a real price once one is provided — see ux-implementation-spec.md#9 -->`.
- Swapping the placeholder for a real price later is then a one-line change (either a hardcoded string, or wiring in the live-Stripe-fetch endpoint described above) — not a layout change, so this doesn't block shipping the comparison table now.

---

## Suggested build order

Independent, low-risk items first; higher-surface-area items last:
1. #5 Welcome copy (trivial, no deps)
2. #6 Reorder buttons (small, no backend change)
3. #8 Last-session column (small backend + frontend)
4. #3 Tour branching (small, isolated to one file)
5. #4 Admin Clients tab move (isolated, new route)
6. #1 Client detail tabs (reuses existing Tabs component, moderate surface)
7. #2 Document pane focus mode (moderate, touches Consult layout)
8. #7 Questionnaire preview modal (new component, shared extraction)
9. #9 Upgrade comparison table (placeholder pricing, no longer blocked)
