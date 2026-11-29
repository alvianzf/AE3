# Practitioner/Admin Journey Audit — Pass B

Scope: practitioner + admin journeys only, as the code implements them today. Client has no login/account/portal — confirmed by reading the code, not just assumed from the brief. Findings below are things that are actually broken, confusing, or inefficient for a practitioner or admin, each tied to the exact file/line that causes it.

---

## Ranked issues

### 1. [HIGH] Questionnaire Activate/Deactivate does nothing — the toggle and its own hint text are both false
**Files:** `app/core_store.py:1001-1011` (comment), `app/core_store.py:1014` (`_insert_questionnaire` hardcodes `is_active = TRUE`), `app/main.py:2927-2951` (`me_create_intake_link`), `web/src/routes/(practitioner)/practitioner/questionnaires/+page.svelte:218-221`

The Questionnaires page tells the practitioner:
> "Your active questionnaire goes to your own clients instead of the site default. Deactivate it any time to fall back to the default."

and, in the edit dialog:
> "Saving creates a new version. Activate it from the list once you're ready for clients to see it."

Neither is true:
- `me_create_intake_link` (the only way any questionnaire ever reaches a client, via the "Get link" button) never reads `is_active` — it works identically against an active or a deactivated questionnaire row (`app/main.py:2927-2951`).
- `_insert_questionnaire` inserts every new version with `is_active = TRUE` unconditionally (`app/core_store.py:1014`) — so a "Save new version" immediately goes live, contradicting the dialog's own "Activate it from the list once you're ready" copy.
- `core_store.py:1003`'s own comment admits it: *"link generation doesn't even look at is_active."*

**Failure scenario:** A practitioner edits a flawed questionnaire, saves, sees "Deactivate" in the list, clicks it believing this hides it from clients — then generates a new "Get link" for that same (now "deactivated") questionnaire for a client, not realizing deactivation never blocked link generation in the first place. Nothing stops them from handing out a link to a questionnaire they just "turned off." Conversely, a brand-new edited version is live the instant it's saved, which may not be what "Activate it from the list" led them to expect.

**Fix:** Either implement the gate the copy promises (don't insert new versions as active by default; have `me_create_intake_link` 404 or warn on an inactive questionnaire), or remove the Activate/Deactivate affordance and its copy entirely if "active" is purely cosmetic/historical. The current state is worse than no feature — it actively misleads.

---

### 2. [MEDIUM-HIGH] Terms of Service still describes client accounts that don't exist
**File:** `web/src/routes/(public)/terms/+page.svelte:32-37`

```
<h2>Client accounts</h2>
<p>
  A client account is created and managed in coordination with your practitioner. Your
  data is visible only to that practitioner, never to any other
  practitioner on the platform. Clients never interact with an autonomous AI.
</p>
```

This is a public, user-facing legal document (not a dev comment) that flatly contradicts the shipped product: clients have no account of any kind. A practitioner who links this page to a client, or a client who reads it after receiving an intake link, will reasonably wonder where their account is, how to log in, or why "account" language appears next to a one-time no-login link. This is also the kind of inaccuracy that matters specifically because it's a Terms of Service page.

**Fix:** Rewrite the section to describe what actually happens — client data is collected via a one-time, no-login intake link and stored only in the practitioner's vault; no client account exists. Should take one paragraph, not a new section.

---

### 3. [MEDIUM] "Patient-reported" distinction in the client record is dead UI with no way to ever trigger
**File:** `web/src/routes/(practitioner)/practitioner/clients/[id]/+page.svelte:58-69` (`PATIENT_REPORTED_PREFIX`, `isPatientReported`, the "Patient-reported" `Chip`)

The comment at line 58 says: *"A client can also add to their own record (POST /api/me/entries) — self-reported entries carry this marker... so it's clear here which ones a practitioner verified vs. what the patient said themselves."*

That endpoint doesn't exist. The only route that creates a `record_entries` row is `POST /api/me/clients/{client_id}/entries` (`app/main.py:3828`), gated by `require_pro_practitioner` — there is no client-writable path left anywhere in the backend (confirmed: `app/auth.py` has no `require_client` dependency anymore, though a stale comment at `app/auth.py:78` still references one: *"Unlike require_practitioner/require_client..."*). So the `isPatientReported()` check and its "Patient-reported" chip can only ever fire on pre-existing rows left over from before the client portal was removed — for every new entry going forward, the chip can never appear.

**Failure scenario:** Low-probability but real: a practitioner sees the "Patient-reported" chip on an old entry, assumes the distinction is a live, working feature of the record ("can my client still add their own entries somewhere I don't know about?"), and either worries about an unreviewed client-writable surface that doesn't exist, or wastes time looking for where a client could still submit one.

**Fix:** Either remove the patient-reported styling/comment (since it's permanently dead for anything written after the client portal's removal), or if the marker is only kept to render legacy rows correctly, say so explicitly in the comment so a future reader doesn't go looking for a live write path that isn't there.

---

### 4. [MEDIUM] No way to search/filter a client's consult history beyond scrolling
**File:** `web/src/routes/(practitioner)/practitioner/consult/+page.svelte:608-638` (`.historylist`, capped at `max-height: 12rem` / `8.5rem` on mobile)

Journey #4 asks how a practitioner finds a specific past consult. Today: pick the client from the sidebar list, then scroll a chronologically-ordered `.historylist` with no search box, no date filter, and no keyword filter — just `s.title ?? s.last_question ?? 'Untitled'`. For a long-running client with dozens of sessions, finding "the consult from three months ago about thyroid labs" means scrolling and reading truncated one-line titles (`.htitle { ...text-overflow: ellipsis; white-space: nowrap; }`, line ~900) with no way to search the question text. The global omni-search (⌘K) only indexes clients by name (`loadOmniIndex` in `+layout.svelte:35-42`), not sessions or their content, so it can't help here either.

**Fix:** Add a simple client-side filter input above the history list (filter by `title`/`last_question` substring, same pattern as the existing `clientSearch` input a few lines above it) — this is a small, low-risk addition given the data is already loaded into `sessions`.

---

### 5. [LOW-MEDIUM] Basic (non-Pro) practitioner's first-run experience is a dead end
**Files:** `web/src/routes/(practitioner)/practitioner/+page.svelte:43-49`, `web/src/routes/(practitioner)/practitioner/+layout.svelte:21-29`, `web/src/routes/(practitioner)/practitioner/upgrade/+page.svelte`

A newly approved, non-Pro practitioner lands on `/practitioner` and sees: "Complete your profile to get started," one button ("Open profile"), and every nav item except Home/Contacts/Profile shown `locked` (Consult, Clients, Library weights, Questionnaires — all `locked: !isPro`). The onboarding checklist (`showChecklist`) never renders for them either, since it's gated on `isPro` (`+page.svelte:13`). Clicking "Open profile" lands on the Profile page, not Upgrade — a practitioner has to separately discover `/practitioner/upgrade` (not in the main nav `items` list at all; it's only reachable, as far as the code shows, by direct URL or from a locked nav item's own in-component prompt, which this audit didn't find wired up in `Rail.svelte`... worth double-checking that a locked nav item actually routes to `/practitioner/upgrade` rather than just rendering disabled).

**Failure scenario:** A practitioner approved on Basic has nothing concrete to do and no clearly signposted next action beyond "Open profile," with no page actually explaining what Pro unlocks beyond the single line on `/practitioner/upgrade` itself (which they have to already know to visit).

**Fix:** Either put the Upgrade page in the Rail nav for non-Pro practitioners, or make the dashboard's "Open profile" button (or a dedicated CTA) point straight at `/practitioner/upgrade`, and confirm clicking a `locked` nav item (Consult/Clients/etc.) actually navigates to Upgrade rather than being a dead disabled link.

---

### 6. [LOW] Stale module-level comment in `app/main.py` still describes a "client portal"
**File:** `app/main.py:1-7`

```python
"""...a practitioner portal (Basic profile
only / Pro adds RAG + a client vault), and a client portal. Real per-role
accounts (app/auth.py) replace v1's single shared passphrase.
"""
```

Purely a dev-facing docstring, zero runtime impact, but it's the very first thing anyone reading this 4,000-line file sees, and it's wrong about the current architecture (no client portal, no client accounts). Cheap to fix, worth doing in the same pass as anything else touching this file.

---

## What already works well

- **Client deletion is a real, complete erasure, not a soft stub.** `vault.delete_client` (`app/vault.py:326-359`) cascades through `session_turns`, `sessions`, `record_entries`, `questionnaire_responses`, and deletes the uploaded file bytes off disk, not just the DB rows — while deliberately keeping a redacted audit trail so the erasure itself is still provable. This is exactly the kind of "boring but correct" GDPR-adjacent behavior that's easy to get wrong.
- **Questionnaire versioning correctly protects in-progress intake links.** Editing a questionnaire (`core_store.edit_questionnaire`, `app/core_store.py:1041-1071`) always creates a brand-new row with a new id rather than mutating the one a client might be mid-way through; `intake_links` snapshots the exact `questionnaire_id` + `questionnaire_version` at link-creation time (`app/vault.py:725-742`), and lookup resolves by that frozen id (`app/main.py:3009`, `3039`). A practitioner editing a questionnaire while a client has an open, unsubmitted link cannot corrupt or shift that client's in-progress form — this is a real "what happens when..." edge case that was clearly thought through, even though the activate/deactivate affordance layered on top of it (issue #1) is broken.
- **Consult 3-pane layout degrades to a sensible mobile pattern.** Below 980px (`consult/+page.svelte:1154-1177`), the Sessions/Chat/Document columns collapse into a tabbed single-pane view with the sidebar as a slide-over panel, confirmed against a design mock per the inline comment — this isn't an afterthought squeeze, it's a deliberate second layout.
- **Stream recovery for the consult AI pipeline is unusually resilient.** The `ask()` flow in `consult/+page.svelte` handles three distinct real failure modes found in production (silent stream end with no `result`/`error` event, a connection that goes fully quiet without closing, and a `replaceState` throwing mid-router-transition) with targeted, commented fixes rather than a generic retry-everything approach.
- **Admin approve/suspend/reject flow is coherent and consistently confirmed.** `admin/users/+page.svelte` uses one shared `Dialog` pattern for every destructive action (suspend practitioner, reject application, suspend admin, suspend client) instead of a mix of native `confirm()` and silent one-click actions — and the superadmin-only controls (admin role changes, last-active-superadmin guard) are gated on both the frontend and backend, not just hidden in the UI.
- **Empty states are handled, not missing.** Clients list, questionnaires list, intake links, files, documents, record entries, and sessions on the client detail page all have explicit, specific empty-state copy (`clients/[id]/+page.svelte:146-236`) rather than a blank div — a small thing done consistently everywhere it was checked.
