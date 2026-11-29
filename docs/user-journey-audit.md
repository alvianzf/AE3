# User Journey Audit — Practitioner/Admin-Only App (post client-portal removal)

Two independent senior-PM subagent passes over the current codebase, run after the client login/portal was removed entirely. Scope is now practitioner + admin only; the client's sole interaction with the app is the one-time, no-login `/intake/[token]` link. Each pass read the actual route files and their `app/main.py`/`app/vault.py`/`app/core_store.py` backends rather than inferring behavior from names. Tags: **[A]** found only by pass A, **[B]** found only by pass B, **[A+B]** found independently by both (none this round — the two passes covered different ground with no literal overlap).

Full raw passes: `journey-audit-pass-a.md`, `journey-audit-pass-b.md`.

---

## Top issues, ranked by real-world practitioner impact

### 1. [A] CRITICAL — A client's intake answers are fetched but never shown anywhere, and opening the client page silently marks them "viewed" anyway
**Files:** `web/.../clients/[id]/+page.ts:5-16`, `web/.../clients/[id]/+page.svelte` (entire file), `app/main.py:3768-3784` (`me_get_intake`), `app/vault.py:789-813`.

The client detail page loads `/me/clients/{id}/intake` — the full questionnaire plus the client's typed/selected answers — and the backend marks it "viewed" as a side effect of that GET. But `+page.svelte` never renders `data.intake` anywhere. Net effect: the "Unviewed intake" dashboard tile and clients-list badge clear themselves the instant a practitioner opens the client, even though the practitioner was never shown the actual answers. The core "client fills out intake → practitioner reviews it" loop is broken end-to-end right now.

**Fix:** Render a "Questionnaire response" panel on the client detail page (reuse the intake page's own per-`input_type` rendering logic against `data.intake.questionnaire.questions` + `data.intake.response.answers`). Also worth deciding whether older responses need a history list, since `get_questionnaire_response` only returns the single latest one.

### 2. [B] HIGH — Questionnaire Activate/Deactivate does nothing, and its own UI copy lies about it
**Files:** `app/core_store.py:1001-1014`, `app/main.py:2927-2951` (`me_create_intake_link`), `web/.../questionnaires/+page.svelte:218-221`.

The UI tells practitioners "Deactivate it any time to fall back to the default" and "Activate it from the list once you're ready for clients to see it." Neither is true: `me_create_intake_link` never checks `is_active` at all, and every new edited version is inserted as `is_active = TRUE` unconditionally — `core_store.py`'s own comment admits link generation doesn't look at the flag. A practitioner can "deactivate" a flawed questionnaire and still hand out a working link to it, believing they'd turned it off.

**Fix:** Either implement the gate the copy promises (block/warn link generation on an inactive questionnaire, don't default new versions to active), or remove the Activate/Deactivate affordance and its copy entirely — right now it's actively misleading, which is worse than not having the feature.

### 3. [A] HIGH — The intake page's file upload only ever does the direct ≤20MB path; the chunked-upload fallback it tells clients to use doesn't exist on the frontend
**Files:** `web/src/routes/intake/[token]/+page.svelte:141-162`, `app/main.py:3078-3128`, `app/main.py:321`.

Any file over 20MB fails with an error telling the client to "use the chunked upload for a larger file" — a path that exists server-side but is never called from the intake page (or anywhere in `web/src`). A client trying to upload a scanned lab PDF over 20MB is simply stuck, with no retry path, on the one page they're ever asked to use.

**Fix:** Wire the intake page's upload to the existing init/chunk/complete sequence for large files, or raise the direct-upload cap to cover realistic lab-PDF sizes and drop the misleading error.

### 4. [A] HIGH — "Copy for email" (the feature that replaced in-app client report viewing) silently drops formatting and images, with no record of whether it was ever actually sent
**File:** `web/src/lib/components/consult/DocumentPane.svelte:100-112, 225-227`.

`copyForEmail()` uses Tiptap's `getText()`, which flattens headings/bold/bullets into indistinguishable plain paragraphs and drops any inserted image entirely — with zero warning either happens. There's also no `copied_at`/`sent_at` tracking in `session_documents`, so a finalized report carries no memory of whether "Copy for email" was ever clicked. Since this is now the *only* way a client ever sees their report, a lossy, unobservable export is a real gap, not a nice-to-have.

**Fix:** Serialize to Markdown or an HTML+plain-text clipboard pair instead of flat `getText()`, surface a placeholder/warning when images would be dropped, and persist a "last copied: <timestamp>" on the document so re-opening a finalized report shows whether it's already gone out.

### 5. [B] MEDIUM-HIGH — Terms of Service still describes client accounts that no longer exist
**File:** `web/src/routes/(public)/terms/+page.svelte:32-37`.

A live, public legal document has a "Client accounts" section describing an account "created and managed in coordination with your practitioner" — directly contradicting the shipped no-login-ever model. This is the one place on this list where the inaccuracy is in a legal document a client might actually read after getting an intake link.

**Fix:** Rewrite the section to describe the real flow — data collected via a one-time, no-login intake link, stored only in the practitioner's vault, no account of any kind.

### 6. [A] MEDIUM — No unsaved-edit warning on the intake page; a fast tab-close can silently lose the client's last answer
**File:** `web/src/routes/intake/[token]/+page.svelte:102-126`.

The 1.2s autosave debounce means closing the tab within ~1 second of a final edit loses that answer with no `beforeunload` guard — and the client likely believes it saved, since the last "Saved" hint is still visible from an earlier field.

**Fix:** Add a `beforeunload` guard while a save is pending.

### 7. [B] MEDIUM — No way to search or filter a client's consult history beyond scrolling
**File:** `web/.../consult/+page.svelte:608-638`.

For a long-running client with dozens of sessions, finding a specific past consult means scrolling a capped-height list of truncated one-line titles — no search box, no date filter, and the global ⌘K omni-search only indexes client names, not sessions.

**Fix:** Add a simple client-side filter input above the history list, same pattern as the existing client-search input nearby — low-risk since the data's already loaded.

### 8. [B] MEDIUM — Dead "Patient-reported" chip references a client-write endpoint that no longer exists
**File:** `web/.../clients/[id]/+page.svelte:58-69`.

The in-code comment says clients can self-add entries via `POST /api/me/entries` — that route is gone (confirmed: no `require_client` dependency exists anywhere in `app/auth.py` anymore, though a stale comment at `app/auth.py:78` still references one). The chip can only ever fire on legacy pre-removal rows now; it's permanently dead for anything new.

**Fix:** Either drop the chip/comment, or explicitly note in the comment that it only renders legacy data, so nobody goes looking for a live client-write path that isn't there.

### 9. [B] LOW-MEDIUM — A Basic (non-Pro) practitioner's first-run experience is a dead end
**Files:** `web/.../practitioner/+page.svelte:43-49`, `.../+layout.svelte:21-29`, `.../upgrade/+page.svelte`.

A newly approved Basic practitioner sees almost every nav item locked, no onboarding checklist (gated on `isPro`), and the only dashboard CTA goes to Profile, not Upgrade — which isn't in the main nav at all. It's worth separately confirming whether clicking a locked nav item actually routes to `/practitioner/upgrade` or is just a disabled link.

**Fix:** Put Upgrade in the nav for non-Pro practitioners, or point the dashboard's CTA straight at it.

### 10. [A] LOW — `/join`'s dead frontend is correct, but the public self-registration API behind it is still fully live with no gate
**Files:** `web/.../join/+page.ts:1-11`, `app/main.py:2184-2207`.

`/join` is deliberately 404'd (confirmed: no live links to it anywhere), so the earlier audit's "404" flag was working as designed, not a bug — **already resolved, no action needed on the frontend**. But `POST /api/practitioners` (public, unauthenticated, creates a `pending` practitioner account) is still fully reachable directly, with no rate-limiting visible and no UI in front of it.

**Fix:** If the single-practice pivot is final, disable/404 this endpoint server-side too, or gate it behind an admin-issued invite token — a conscious decision either way, rather than leaving a live unauthenticated write endpoint by omission.

---

## Minor / lower-priority

- **[A]** Admin Settings' "AI Agent Team" panel silently shows fabricated example numbers when real usage is empty, with no "sample data" label (`admin/settings/+page.svelte:66-78`).
- **[A]** Dead `client: '/client'` entry in the shared `LANDING` map (`web/src/lib/session.ts:7-11`) — harmless today, but would silently 404 rather than fail loudly if a future bug ever returned `role: 'client'`.
- **[B]** Stale module-level docstring in `app/main.py:1-7` still describes "a client portal" — zero runtime impact, but it's the first thing anyone reading this file sees.

---

## What already works well (do not touch)

- **Questionnaire builder (practitioner + admin):** correct "initial" vs "followup" handling, non-destructive auto-prefill of the four client-mapped fields, and a read-only site-default fallback view.
- **Intake link page UX:** themed, no-login, repeater/fixed-grid questions, a correct "invalid" vs "already submitted" (410) vs active distinction, and a deliberate, correct fix for a real Svelte autosave-reactivity trap.
- **Questionnaire versioning correctly protects in-progress intake links** — editing a questionnaire never mutates the row a client might be mid-fill on; links snapshot the exact id+version at creation time. (The Activate/Deactivate affordance layered on top is broken — issue #2 — but the underlying versioning safety is solid.)
- **Client deletion is a real, complete erasure**, not a soft stub — cascades through sessions/entries/responses and deletes files off disk, while keeping a redacted audit trail.
- **Admin Users page:** permission gating matches the actual backend boundary (not just hidden buttons), one shared confirm dialog for every destructive action, sensible omni-search.
- **Admin ↔ practitioner switcher:** now a plain link under one shared session — exactly the right fix for the one-account-does-both model, with the old session-swap bug's removal explicitly documented in a comment.
- **Consult session start, SSE stream recovery, and the 3-pane → mobile-tab layout:** all show real attention to actual failure modes (slow LLM, silently-dead streams, narrow viewports) rather than happy-path-only code.
- **`/coach/[id]` public profile + contact form:** cleanly matches the new model — no account to create, a direct contact-inquiry form, and a live approval-status check so a stale prerendered page can't route a message to a suspended practitioner.
- **Empty states** are handled with specific copy everywhere checked (clients, questionnaires, links, files, documents, sessions) — not a blank div anywhere.

---

## Note: findings now moot from the previous (pre-removal) audit

The prior `user-journey-audit.md` (before the client portal was removed) flagged: zero confirmation after client self-signup, a broken site-default-questionnaire fallback for new clients, and no client-facing place to view a finalized Client Report. All three are now moot — that entire surface no longer exists, by design, not by omission.
