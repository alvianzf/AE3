<script lang="ts">
	import { onMount, onDestroy, tick } from 'svelte';
	import { page } from '$app/state';
	import { replaceState } from '$app/navigation';
	import { get, post, put } from '$lib/api';
	import { streamConsult, type RetrievalMode } from '$lib/consultStream';
	import { streamDocumentDraft } from '$lib/documentStream';
	import { toast } from '$lib/stores/toast';
	import TextField from '$lib/components/TextField.svelte';
	import Button from '$lib/components/Button.svelte';
	import Chip from '$lib/components/Chip.svelte';
	import Icon from '$lib/components/Icon.svelte';
	import Spinner from '$lib/components/Spinner.svelte';
	import { renderAnswerHtml, resolveCitationsForDocument } from '$lib/markdown';
	import { formatClientRecordMarkdown } from '$lib/recordFormat';
	import { fuzzyMatch } from '$lib/fuzzy';
	import ImagePreviewStrip from '$lib/components/ImagePreviewStrip.svelte';
	import { extractPastedImages, readImageFiles } from '$lib/imagePaste';
	import DocumentPane from '$lib/components/consult/DocumentPane.svelte';
	import Dialog from '$lib/components/Dialog.svelte';

	let { data } = $props();

	// Consult Draft Editor — the document pane's own client/session state.
	// `activePane` only matters below 980px, where the 3-column grid
	// collapses to one visible pane at a time (CSS, @media block below).
	let activePane = $state<'sessions' | 'chat' | 'doc'>('chat');
	let docKind = $state<'clinician_note' | 'client_report' | 'care_plan'>('clinician_note');
	// Temporarily widens the document pane while actively drafting a long
	// client report (ux-implementation-spec.md#2) — toggled from inside
	// DocumentPane itself.
	let focusMode = $state(false);
	let sidebarCollapsed = $state(
		typeof window !== 'undefined' && window.localStorage.getItem('fhc_consult_sidebar_collapsed') === '1'
	);
	function toggleSidebar() {
		sidebarCollapsed = !sidebarCollapsed;
		if (typeof window !== 'undefined') {
			window.localStorage.setItem('fhc_consult_sidebar_collapsed', sidebarCollapsed ? '1' : '0');
		}
	}
	let docPaneCollapsed = $state(
		typeof window !== 'undefined' && window.localStorage.getItem('fhc_consult_doc_collapsed') === '1'
	);
	function toggleDocPane() {
		docPaneCollapsed = !docPaneCollapsed;
		if (typeof window !== 'undefined') {
			window.localStorage.setItem('fhc_consult_doc_collapsed', docPaneCollapsed ? '1' : '0');
		}
	}
	const EMPTY_DOCUMENTS = { clinician_note: null, client_report: null, care_plan: null };
	let documents = $state<Record<string, any>>({ ...EMPTY_DOCUMENTS });

	// A citation or AI-drafted paragraph in the document can point back at
	// a specific chat turn only when the exact source it cites appears in
	// exactly one turn's own sources — a document synthesizes every turn's
	// sources into one flattened list (app/reasoning/reasoner.py's
	// _flatten_turn_sources), so a citation doesn't always map to a single
	// turn; this is a best-effort match, not a guarantee.
	function flashTurn(documentId: string | null, locator: string) {
		if (!documentId) return;
		const matches = turns
			.map((t, i) => ({ i, hit: (t.sources ?? []).some((s: any) => s.document_id === documentId && s.locator === locator) }))
			.filter((m) => m.hit);
		if (matches.length !== 1) return;
		const el = document.querySelector(`[data-turn="${matches[0].i}"]`);
		if (!el) return;
		el.scrollIntoView({ behavior: 'smooth', block: 'center' });
		el.classList.add('flash');
		setTimeout(() => el.classList.remove('flash'), 900);
		if (window.matchMedia('(max-width: 980px)').matches) activePane = 'chat';
	}
	let clientId = $state('');
	let clientSearch = $state('');
	const filteredClients = $derived(
		(data.clients ?? []).filter((c: any) =>
			fuzzyMatch(clientSearch, c.name, c.email)
		)
	);
	const selectedClient = $derived((data.clients ?? []).find((c: any) => c.id === clientId));

	let quickEntryOpen = $state(false);
	let quickEntryKind = $state('lab');
	let quickEntryContent = $state('');
	let savingQuickEntry = $state(false);
	let rightTab = $state<'drafts' | 'record'>('drafts');
	let clientRecord = $state<{ entries: any[]; clinical_state: any[] }>({ entries: [], clinical_state: [] });
	let loadingRecord = $state(false);
	const consultFlaggedMarkers = $derived(
		(clientRecord.clinical_state ?? []).filter((m: any) => m.flag === 'high' || m.flag === 'low')
	);
	const consultFlaggedHighlights = $derived.by(() => {
		const out: Array<{ text: string; source: string }> = [];
		for (const e of clientRecord.entries ?? []) {
			const src = e.file?.original_name ?? e.kind;
			for (const h of e.file?.ai_highlights ?? []) {
				if (h?.severity === 'flag' && h?.text) out.push({ text: h.text, source: src });
			}
		}
		return out;
	});
	const CONSULT_STARTERS = [
		{ label: 'Interpret flagged labs', prompt: 'Interpret all flagged functional lab markers and missing values for this client, explaining root-cause mechanisms.' },
		{ label: 'Check interactions', prompt: 'Review all active medications, supplements, and gut/liver findings for contraindications or timing cautions.' },
		{ label: 'Build 3-phase protocol', prompt: 'Design a sequenced 3-phase functional medicine protocol (Phase 1: Gut/Foundations, Phase 2: Targeted Repletion & Detox, Phase 3: Maintenance) with follow-up labs.' },
		{ label: 'Missing follow-up labs', prompt: 'What targeted follow-up lab panels or missing markers are indicated next based on this client’s current chart?' }
	];
	function applyStarterPrompt(promptText: string) {
		question = promptText;
	}

	async function loadClientRecord(id: string) {
		if (!id) {
			clientRecord = { entries: [], clinical_state: [] };
			return;
		}
		loadingRecord = true;
		try {
			clientRecord = await get(fetch, `/me/clients/${id}/record`);
		} catch {
			clientRecord = { entries: [], clinical_state: [] };
		} finally {
			loadingRecord = false;
		}
	}

	$effect(() => {
		loadClientRecord(clientId);
	});

	async function saveQuickEntry(e: Event) {
		e.preventDefault();
		if (!clientId || !quickEntryContent.trim()) return;
		savingQuickEntry = true;
		try {
			await post(fetch, `/me/clients/${clientId}/entries`, {
				kind: quickEntryKind,
				content: quickEntryContent.trim()
			});
			toast('Added to client record.');
			quickEntryContent = '';
			quickEntryOpen = false;
			await loadClientRecord(clientId);
		} catch (err: any) {
			toast(err?.message || 'Failed to add entry', 'alert');
		} finally {
			savingQuickEntry = false;
		}
	}

	// The session this conversation continues — kept so a second "Ask"
	// actually carries the first question's context forward instead of
	// silently starting a brand-new session every time (specs/v4/04-known-
	// issues.md#h4). Cleared whenever the practitioner switches clients or
	// starts a new chat.
	let sessionId = $state('');
	let turns = $state<any[]>([]);
	let loadingHistory = $state(false);

	// Opening AI briefing of the patient and histories up to consultation point
	let initialSummary = $state<string | null>(null);
	let loadingSummary = $state(false);
	let briefingOpen = $state(true);

	// The briefing call is a real LLM round-trip and can run 15-35s+ for a
	// client with a lot of history — a static spinner with no feedback for
	// that long reads as "hung" to anyone testing it (found live). These two
	// timers swap the loading copy at 8s and 20s so it's obvious the wait is
	// expected, not broken. Cleared on completion (success or error) and on
	// unmount so they never fire against a gone/replaced session.
	let briefingStage = $state(0);
	let briefingTimer1: ReturnType<typeof setTimeout> | undefined;
	let briefingTimer2: ReturnType<typeof setTimeout> | undefined;
	function clearBriefingTimers() {
		clearTimeout(briefingTimer1);
		clearTimeout(briefingTimer2);
		briefingTimer1 = undefined;
		briefingTimer2 = undefined;
	}
	const BRIEFING_MESSAGES = [
		'Synthesizing patient profile and consultation history up to this consultation point.',
		'Still working — a long consultation history can take a bit longer to synthesize.',
		"Still going. Longer histories take longer, but this hasn't failed — hang tight."
	];
	onDestroy(clearBriefingTimers);

	// GPT/Claude-style history rail: every past consultation for the
	// currently selected client, clickable to reload it into the thread.
	let sessions = $state<any[]>([]);
	// No search over past sessions for a long-running client meant finding
	// an old consult was pure scroll-and-skim (journey-audit finding #7).
	// `sessions` is already fully loaded client-side, so this is a plain
	// client-side filter, same pattern as clientSearch above.
	let historySearch = $state('');
	const filteredSessions = $derived(
		sessions.filter((s: any) =>
			fuzzyMatch(historySearch, s.title, s.last_question)
		)
	);
	let loadingSessions = $state(false);
	async function loadSessions(id: string) {
		if (!id) {
			sessions = [];
			return;
		}
		loadingSessions = true;
		try {
			// A session is created as soon as a question is sent (app/main.py's
			// /api/me/consult) or when initialized with an AI briefing.
			sessions = (await get(fetch, `/me/clients/${id}/sessions`)).filter((s: any) => s.turns > 0 || s.id === sessionId);
		} catch {
			sessions = [];
		} finally {
			loadingSessions = false;
		}
	}

	async function initSession(id: string) {
		// Reentrancy guard: without it, selecting a client (which
		// auto-starts a session) racing a manual "New session" click — or
		// just a doubled click — fires two concurrent /sessions/init calls
		// that land at nearly the same timestamp, leaving two near-
		// identical in_progress sessions behind. loadingSummary alone isn't
		// enough since it's also read reactively elsewhere; this flag is
		// purely a call-in-flight latch.
		if (!id || asking || loadingSummary) return;
		loadingSummary = true;
		briefingStage = 0;
		briefingTimer1 = setTimeout(() => (briefingStage = 1), 8000);
		briefingTimer2 = setTimeout(() => (briefingStage = 2), 20000);
		initialSummary = null;
		sessionId = '';
		turns = [];
		try {
			const res = await post(fetch, `/me/clients/${id}/sessions/init`, {});
			sessionId = res.id;
			initialSummary = res.initial_summary ?? null;
			briefingOpen = true;
			turns = [];
			documents = { ...EMPTY_DOCUMENTS };
			await loadSessions(id);
			pollForAutoDraft(id, sessionId);
		} catch (err: any) {
			toast(err?.message || 'Could not start consultation session.', 'alert');
		} finally {
			clearBriefingTimers();
			loadingSummary = false;
		}
	}

	// _auto_draft_session_documents runs in a backend BackgroundTasks job,
	// well after /sessions/init already returned — found live, 2026-11-26:
	// the document pane stayed permanently blank for a practitioner who
	// started a session and simply stayed on the page, because nothing
	// ever re-fetched once the background drafting finished. Polls the
	// session a few times with backoff; stops early if the practitioner
	// has since switched to a different session (sessionId changed) or a
	// turn has already been asked (autoRedraftDocument will keep both
	// documents current from here on, so this poll's job is done).
	async function pollForAutoDraft(clientIdAtStart: string, sessionIdAtStart: string) {
		const delaysMs = [3000, 3000, 5000, 5000, 10000];
		for (const delay of delaysMs) {
			await new Promise((r) => setTimeout(r, delay));
			if (sessionId !== sessionIdAtStart || turns.length) return;
			try {
				const s = await get(fetch, `/me/clients/${clientIdAtStart}/sessions/${sessionIdAtStart}`);
				if (sessionId !== sessionIdAtStart) return;
				if (s.documents?.clinician_note || s.documents?.client_report) {
					documents = s.documents;
					return;
				}
			} catch {
				return;
			}
		}
	}

	async function loadSession(id: string) {
		if (!clientId || asking) return;
		loadingHistory = true;
		try {
			const s = await get(fetch, `/me/clients/${clientId}/sessions/${id}`);
			sessionId = s.id;
			initialSummary = s.initial_summary ?? null;
			briefingOpen = true;
			// Stored turns only have one timestamp (when the turn was written);
			// live-asked turns below track ask vs. answer separately, but that
			// distinction isn't in the database, so both map to the same value here.
			turns = (s.turns ?? []).map((t: any) => ({ asked_at: t.created_at, answered_at: t.created_at, ...t }));
			documents = s.documents ?? { ...EMPTY_DOCUMENTS };
		} catch {
			toast('Could not load that conversation.', 'alert');
		} finally {
			loadingHistory = false;
		}
	}

	let autoRedrafting = $state<Record<string, boolean>>({ clinician_note: false, client_report: false });
	// Set by DocumentPane (bind:dirty) while unsaved manual edits exist.
	let docDirty = $state(false);
	async function autoRedraftDocument(kind: 'clinician_note' | 'client_report') {
		if (!sessionId || autoRedrafting[kind] || (kind === docKind && docDirty) || documents[kind]?.status === 'final') return;
		autoRedrafting[kind] = true;
		try {
			let text = '';
			let sources: any[] = [];
			for await (const ev of streamDocumentDraft(clientId, sessionId, kind)) {
				if (ev.event === 'result') {
					text = ev.text;
					sources = ev.sources;
				}
			}
			if (!text) return;
			const html = resolveCitationsForDocument(text, sources);
			const saved = await put(
				fetch,
				`/me/clients/${clientId}/sessions/${sessionId}/documents/${kind}`,
				{ content: html, status: documents[kind]?.status ?? 'draft' }
			);
			documents[kind] = saved;
		} catch {
			/* best-effort — practitioner can still click Update from chat / Regenerate. */
		} finally {
			autoRedrafting[kind] = false;
		}
	}

	async function autoRedraftBothDocuments() {
		await autoRedraftDocument('clinician_note');
		await autoRedraftDocument('client_report');
	}

	async function selectClient(id: string) {
		if (asking || clientId === id) return;
		// Picking a client no longer auto-starts a session (and its real
		// AI-briefing call) — that's now an explicit "Start new session" CTA
		// in the empty chat pane, so opening a client's record for a reason
		// other than consulting (e.g. just checking their history) doesn't
		// spend an LLM call and create a session row nobody asked for.
		clientId = id;
		sessionId = '';
		turns = [];
		initialSummary = null;
		documents = { ...EMPTY_DOCUMENTS };
	}

	async function newChat() {
		if (asking || !clientId) return;
		question = '';
		await initSession(clientId);
	}

	onMount(async () => {
		loadScopes();
		const qClient = page.url.searchParams.get('client');
		const qSession = page.url.searchParams.get('session');
		// No auto-picking the first client in the list — landing here should
		// require an explicit choice, not silently open whoever happens to
		// sort first (found live: this looked like the page "chose" a
		// patient on your behalf, which for clinical data should never be
		// implicit). Only a real deep link (a URL that already names a
		// client) restores a selection.
		clientId = qClient ?? '';
		if (qSession && qClient) {
			await loadSession(qSession);
		}
		// A deep link that names a client but no session lands on the same
		// "start a new session" CTA as picking the client manually — no
		// auto-init here either.
		// Deep-link from the client detail page's document list
		// (?pane=doc&kind=clinician_note) straight into the document pane.
		if (page.url.searchParams.get('pane') === 'doc') activePane = 'doc';
		const qKind = page.url.searchParams.get('kind');
		if (qKind === 'clinician_note' || qKind === 'client_report') docKind = qKind;
	});

	// Keeps the session history list in sync with whichever client is
	// selected — no longer auto-starts a session on switch (that's the
	// explicit "Start new session" CTA now); carrying the old session
	// forward into a different client's context would be a real safety
	// issue regardless, so selectClient above already clears it.
	$effect(() => {
		loadSessions(clientId);
	});

	// Keeps the URL in sync with which client/session is open, so a refresh
	// (or a copy-pasted link) lands back on the same conversation instead of
	// reverting to the unselected default — found live: refreshing mid-
	// conversation silently dropped back to "pick a client." replaceState,
	// not goto — this reflects state in the URL bar without a navigation or
	// reload of its own.
	//
	// Found live, 2026-09-15: on the very first arrival at this page (never
	// on a later in-app remount), the whole sidebar went unclickable —
	// every button rendered fine but did nothing. Root cause: this effect
	// ran (and called replaceState) while SvelteKit's router was still
	// mid-transition into the page; replaceState can throw in that window,
	// and an uncaught error inside a $effect breaks reactivity for the rest
	// of the component, not just this effect — which reads as "nothing is
	// clickable" with no visible error. try/catch makes this a non-fatal
	// nicety instead of a page-breaking one; building an absolute URL via
	// `new URL` (instead of a bare relative string) is also the more
	// correct way to call replaceState regardless.
	$effect(() => {
		const params = new URLSearchParams();
		if (clientId) params.set('client', clientId);
		if (sessionId) params.set('session', sessionId);
		try {
			const url = new URL(page.url);
			url.search = params.toString();
			replaceState(url, {});
		} catch {
			/* URL sync is a nicety — must never take the rest of the page down with it */
		}
	});

	let question = $state('');
	// General lookup (default): fast hybrid pgvector + RRF + MiniLM pre-filter
	// lookup, no multi-hop graph traversal. Deep research: seed search +
	// LLM-judged graph traversal — thorough, slower. Alongside each other,
	// not a replacement (app/retrieval/general_lookup.py).
	let retrievalMode = $state<string>('general_lookup');
	// A hard library scope (app/graph/store.py's in_scope()) — when set,
	// a source outside the chosen folder/tag is invisible to every
	// retrieval path, so "" (no scope) must stay the default: the whole
	// library at or above the grade bar, unchanged from before this
	// existed.
	let scopeFolders = $state<string[]>([]);
	let scopeTopics = $state<string[]>([]);
	let scopeFolder = $state('');
	let scopeTopic = $state('');
	async function loadScopes() {
		try {
			const { folders, topics } = await get(fetch, '/me/knowledge/scopes');
			scopeFolders = folders;
			scopeTopics = topics;
		} catch {
			scopeFolders = [];
			scopeTopics = [];
		}
	}
	let asking = $state(false);
	// The question currently in flight, shown as its own chat bubble
	// immediately (GPT/Claude both echo the user's message before the
	// answer exists) instead of waiting for the SSE stream's `result` event.
	let pendingQuestion = $state('');
	let steps = $state<{
		agent: string; status: 'running' | 'done' | 'error';
		input_tokens?: number; output_tokens?: number; duration_s?: number; progress?: string;
		// Short source titles for a hop in progress — `checking` while the
		// relevance-judging call is in flight (what's being considered),
		// replaced by `kept` once it completes (what survived) — see
		// consultStream.ts's agent_progress docstring for the two shapes.
		checking?: string[]; kept?: string[];
	}[]>([]);
	// The Reasoner's answer text as it streams in (answer_delta events) —
	// shown live in place of the generic "Answering…" spinner, the same
	// progressive-text experience GPT/Claude chat gives. Cleared once the
	// terminal `result` event lands; that event's (possibly Checker-edited)
	// text is what actually gets pushed into `turns`, not this — a brief
	// settle at the end is the honest tradeoff for a safety check that has
	// to run on the complete answer, not something streamable itself.
	let streamingAnswer = $state('');
	// The Reasoner's raw chain-of-thought (reasoning_delta events), when the
	// active model exposes one — unverified, never checked against evidence,
	// never saved into `turns`. Shown only while it's arriving, to replace
	// dead air during a model's thinking pass with something honest instead
	// of a spinner; cleared the moment real answer text starts streaming.
	let streamingThinking = $state('');
	// Aborts the in-flight fetch if the practitioner navigates away mid-consult
	// — see the note in consultStream.ts on what this does and doesn't stop
	// server-side (specs/v4/04-known-issues.md#m4).
	let abortController: AbortController | null = null;
	onDestroy(() => abortController?.abort());

	// Practitioner-facing labels only — the underlying agent/event names
	// (seed_search, traversal, reasoner, checker) are unchanged everywhere
	// else (SSE events, step_times keys, AGENT_LABELS' own dict keys).
	const AGENT_LABELS: Record<string, string> = {
		discover: 'Finding sources', traversal: 'Connecting the dots', lookup: 'Lookup',
		reasoner: 'Answering', checker: 'Checking the facts', turbo_draft: 'Answering (turbo)'
	};

	const MODE_LABELS: Record<string, string> = {
		deep_research: 'Deep research', general_lookup: 'General lookup', turbo: 'Turbo (risky)'
	};

	// The answer is rendered as sanitized Markdown ($lib/markdown.ts); [S1]/
	// [K1]… citation markers become clickable buttons within that HTML, so a
	// click on them is handled by delegation here rather than a Svelte
	// onclick per part the way the old plain-text renderer did it.
	function answerHtml(t: any) {
		const titles = new Map<string, string>((t.sources ?? []).map((s: any) => [s.label, s.title]));
		return renderAnswerHtml(t.answer, titles);
	}

	function onAnswerClick(e: MouseEvent, t: any) {
		const btn = (e.target as HTMLElement).closest('.cite') as HTMLElement | null;
		if (!btn) return;
		const label = btn.dataset.cite;
		const s = (t.sources ?? []).find((src: any) => src.label === label);
		// Found live, 2026-12-02: the old behavior only scrolled to the
		// sources accordion entry — which sat collapsed by default, so the
		// click visibly did nothing most of the time. A chunk citation has
		// a real document + passage to jump to, so open it directly, the
		// same action the accordion's own "open in library" button already
		// does. Only an entity-kind source (no single document) still
		// falls back to expanding the accordion and scrolling to it.
		if (s?.kind === 'chunk' && s.document_id) {
			openInLibrary(s);
			return;
		}
		const el = document.getElementById(`source-${label}`);
		el?.closest('details')?.setAttribute('open', '');
		el?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
	}

	// Opens in a new tab, already scrolled to the exact passage/page this
	// citation points to (specs/v6.8/02) — a separate action from the
	// scroll-to-accordion one above, not a replacement for it.
	function openInLibrary(s: any) {
		const url = `/practitioner/knowledge/${s.document_id}?locator=${encodeURIComponent(s.locator ?? '')}`;
		window.open(url, '_blank', 'noopener');
	}

	function timeLabel(iso: string | number | undefined) {
		if (!iso) return '';
		const d = new Date(iso);
		return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
	}

	function calDay(iso: string | undefined) {
		if (!iso) return '–';
		const d = new Date(iso);
		return Number.isNaN(d.getTime()) ? '–' : String(d.getDate());
	}

	function calMonth(iso: string | undefined) {
		if (!iso) return '';
		const d = new Date(iso);
		return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString([], { month: 'short' });
	}

	function failRunningSteps() {
		// Previously an error left any still-"running" step pulsing forever —
		// nothing ever marked it failed, so the UI looked like it was still
		// working on a request that had actually died (specs/v4/04-known-
		// issues.md#m3).
		steps = steps.map((s) => (s.status === 'running' ? { ...s, status: 'error' } : s));
	}

	// Chat thread auto-scrolls to the newest message/step the way GPT and
	// Claude's own web UIs do — the composer stays pinned, the transcript
	// above it scrolls, and it should follow along while streaming.
	let threadEl: HTMLDivElement | undefined;
	$effect(() => {
		turns.length; asking; steps.length; pendingQuestion;
		tick().then(() => threadEl?.scrollTo({ top: threadEl.scrollHeight, behavior: 'smooth' }));
	});

	// Recovers from a stream that never delivered its final `result`/`error`
	// event — reload from the server the same way a manual page refresh
	// would, whether the connection quietly ended with nothing or had to be
	// aborted after going stale.
	//
	// Found live, 2026-09-15: a single immediate attempt often ran *before*
	// the backend had actually finished — the checker's bounded-retry path
	// (reasoner -> checker -> retry-reasoner -> retry-checker, up to 4
	// sequential LLM calls before the stream's own `result` event) can
	// still be mid-flight when the stall watchdog fires, so the very first
	// recovery fetch found nothing and gave up, reading as "nothing
	// happened" even though the backend was seconds from finishing. Now
	// polls: the backend's own per-call ceiling (_CHAT_TIMEOUT_SECONDS,
	// app/clients/llm_client.py) is 90s, so if it hasn't produced a result
	// within a healthy margin past that, it isn't going to.
	const RECOVERY_POLL_MS = 5_000;
	const RECOVERY_MAX_MS = 90_000;
	async function recoverMissingResult() {
		const priorTurnCount = turns.length;
		const priorSessionIds = new Set(sessions.map((s) => s.id));
		const deadline = Date.now() + RECOVERY_MAX_MS;
		for (;;) {
			if (sessionId) {
				await loadSession(sessionId);
				if (turns.length > priorTurnCount) {
					void autoRedraftBothDocuments();
					return;
				}
			} else {
				await loadSessions(clientId);
				const found = sessions.find((s) => !priorSessionIds.has(s.id));
				if (found) {
					await loadSession(found.id);
					void autoRedraftBothDocuments();
					return;
				}
			}
			if (Date.now() >= deadline) return;
			await new Promise((r) => setTimeout(r, RECOVERY_POLL_MS));
		}
	}

	let consultImages = $state<string[]>([]);
	let consultFileEl: HTMLInputElement | undefined = $state();
	let uploadingConsultDoc = $state(false);

	async function onConsultPaste(e: ClipboardEvent) {
		const added = await extractPastedImages(e, consultImages.length);
		if (added.length) consultImages = [...consultImages, ...added].slice(0, 4);
	}

	async function onConsultPickFiles(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const files = Array.from(input.files ?? []);
		if (!files.length) return;

		const imageFiles = files.filter((f) => f.type.startsWith('image/'));
		const docFiles = files.filter((f) => !f.type.startsWith('image/'));

		if (imageFiles.length) {
			const dt = new DataTransfer();
			for (const f of imageFiles) dt.items.add(f);
			const added = await readImageFiles(dt.files, consultImages.length);
			if (added.length) consultImages = [...consultImages, ...added].slice(0, 4);
		}

		if (docFiles.length) {
			uploadingConsultDoc = true;
			try {
				for (const docFile of docFiles) {
					const fd = new FormData();
					fd.append('file', docFile);
					fd.append('client_id', clientId);
					const res = await post(fetch, '/me/consult/upload', fd);
					if (res?.target === 'client') {
						await loadClientRecord(clientId);
						toast(`Uploaded "${docFile.name}" → Client Record (ready in chat).`);
					} else {
						toast(`Uploaded "${docFile.name}" → Personal Library (ingesting in background).`);
					}
				}
			} catch (err: any) {
				toast(err?.message || 'Document upload failed.', 'alert');
			} finally {
				uploadingConsultDoc = false;
			}
		}

		input.value = '';
	}

	async function ask(e: Event) {
		e.preventDefault();
		if (!clientId || (!question.trim() && consultImages.length === 0) || asking) return;
		const askedQuestion = question;
		const askedImages = [...consultImages];
		const askedAt = new Date().toISOString();
		pendingQuestion = askedQuestion.trim() || `[${askedImages.length} attached image${askedImages.length === 1 ? '' : 's'}]`;
		question = '';
		consultImages = [];
		asking = true;
		steps = [];
		streamingAnswer = '';
		streamingThinking = '';
		abortController = new AbortController();
		let gotResult = false;
		let gotError = false;
		let stalled = false;
		// Found live, deep research mode specifically: sometimes the
		// connection doesn't cleanly end at all — it just stops delivering
		// events partway through (most likely something upstream of this
		// app buffering/dropping the tail of a long-running response) and
		// the browser's fetch() sits open indefinitely, so the "stream
		// ended with nothing" recovery below never even runs. A watchdog
		// catches that case too: if too long passes with no event at all,
		// treat it as stuck and abort proactively rather than wait forever.
		let lastEventAt = Date.now();
		// 220s, not 110s — found live: the checker's bounded-retry path
		// (reasoner -> checker -> retry-reasoner -> retry-checker, up to 4
		// sequential LLM calls before the stream's own `result` event) hit
		// 117.88s end to end under real latency variance, with one single
		// phase alone spiking to 99.37s — too close to the old 110s
		// threshold for comfort. 220s stays comfortably above the worst
		// real case seen so far while still catching a genuinely dead
		// connection well before a practitioner would give up waiting on
		// their own.
		const STALL_MS = 220_000;
		const stallWatch = setInterval(() => {
			if (Date.now() - lastEventAt > STALL_MS) {
				stalled = true;
				abortController?.abort();
			}
		}, 5000);
		try {
			// Client switching is disabled while `asking` (see the disabled
			// bindings below), so clientId/sessionId can't change out from
			// under this request — no separate "which client was this for"
			// tracking needed the way a mid-flight switch would otherwise require.
			for await (const ev of streamConsult(clientId, askedQuestion, sessionId, abortController.signal, retrievalMode as RetrievalMode, scopeFolder, scopeTopic, askedImages)) {
				lastEventAt = Date.now();
				if (ev.event === 'agent_start') {
					steps = [...steps, { agent: ev.agent, status: 'running' }];
				} else if (ev.event === 'agent_progress') {
					// A traversal hop is a real ~60-100s round-trip each — without
					// this, "running…" sat unchanged for the whole multi-minute
					// span, indistinguishable from the request actually being stuck.
					if (ev.checking) {
						// Sent right before the judging call starts — the
						// expensive, silent part of a hop — so there's
						// something to show for the whole span, not just
						// once it's done.
						const progress = `hop ${ev.hop}/${ev.max_depth} · checking ${ev.checking.length} source${ev.checking.length === 1 ? '' : 's'}…`;
						steps = steps.map((s) =>
							s.agent === ev.agent && s.status === 'running'
								? { ...s, progress, checking: ev.checking, kept: undefined }
								: s
						);
					} else {
						const progress = `hop ${ev.hop}/${ev.max_depth} · ${ev.relevant}/${ev.candidates} relevant · ${ev.duration_s}s`;
						steps = steps.map((s) =>
							s.agent === ev.agent && s.status === 'running'
								? { ...s, progress, checking: undefined, kept: ev.kept }
								: s
						);
					}
				} else if (ev.event === 'agent_done') {
					steps = steps.map((s) =>
						s.agent === ev.agent && s.status === 'running'
							? { ...s, status: 'done', input_tokens: ev.input_tokens, output_tokens: ev.output_tokens, duration_s: ev.duration_s }
							: s
					);
				} else if (ev.event === 'reasoning_delta') {
					streamingThinking += ev.text;
				} else if (ev.event === 'answer_delta') {
					// Real answer text has started — whatever thinking was
					// showing is done, so drop it rather than let it keep
					// growing stale underneath the real answer.
					streamingThinking = '';
					streamingAnswer += ev.text;
				} else if (ev.event === 'result') {
					gotResult = true;
					sessionId = ev.session_id;
					streamingAnswer = '';
					streamingThinking = '';
					turns = [...turns, { question: askedQuestion, asked_at: askedAt, answered_at: new Date().toISOString(), ...ev }];
					loadSessions(clientId);
					void autoRedraftBothDocuments();
				} else if (ev.event === 'error') {
					gotError = true;
					streamingAnswer = '';
					streamingThinking = '';
					failRunningSteps();
					toast(ev.message, 'alert');
				}
			}
			// Found live: the stream sometimes ends with neither a `result`
			// nor an `error` event — the backend had actually finished and
			// saved the turn, but the last SSE frame never reached the
			// client, so the answer only appeared after a manual page
			// refresh. Recover the same way a refresh would: reload the
			// session (or, for a brand-new one, the practitioner's now-
			// current history list) from the server instead of leaving the
			// UI stuck showing nothing.
			if (!gotResult && !gotError) await recoverMissingResult();
		} catch (err: any) {
			if (stalled) {
				// The watchdog aborted a connection that had gone quiet too
				// long — same recovery as the "stream ended with nothing"
				// case above, just reached via an explicit abort instead of
				// the loop exiting on its own.
				await recoverMissingResult();
			} else {
				failRunningSteps();
				if (err?.name !== 'AbortError') toast(err.message, 'alert');
			}
		} finally {
			clearInterval(stallWatch);
			asking = false;
			pendingQuestion = '';
			streamingAnswer = '';
			streamingThinking = '';
			abortController = null;
		}
	}
</script>

<svelte:head><title>Consult — Practitioner portal</title></svelte:head>

{#snippet turnView(t: any)}
	{#if t.retrieval_mode === 'turbo'}
		<div class="turbo-banner">
			<Icon name="bolt" size={14} />
			Turbo mode — answered from general knowledge, not verified before you see it.
		</div>
	{/if}
	<div class="rh">
		{#if t.check?.verdict}
			<Chip tone={t.check.verdict === 'pass' ? 'ok' : 'warn'}>{t.check.verdict}</Chip>
		{:else}
			<Chip tone="neutral">not independently checked</Chip>
		{/if}
		{#if t.revised}<Chip tone="accent">revised</Chip>{/if}
		{#if t.total_time_s}<Chip tone="neutral">{t.total_time_s}s total</Chip>{/if}
		{#if t.searched?.length}
			<!-- "What did it even look at" — a different, real question from
			     "Sources" below (which only lists what the answer actually
			     cites). A small badge next to the verdict, not a full line:
			     answers it in one click without competing with the answer
			     text for attention. -->
			<details class="searched-acc">
				<summary><Chip tone="neutral">{t.searched.length} source{t.searched.length === 1 ? '' : 's'} searched</Chip></summary>
				<ul class="searched-list">
					{#each t.searched as d (d.document_id ?? d.title)}
						<li>
							<Chip tone={d.cited ? 'accent' : 'neutral'}>{d.cited ? 'cited' : 'considered'}</Chip>
							{#if d.document_id}
								<button type="button" class="searched-title" onclick={() => openInLibrary(d)}>{d.title}</button>
							{:else}
								<span class="searched-title">{d.title}</span>
							{/if}
						</li>
					{/each}
				</ul>
			</details>
		{/if}
		{#if t.answered_at}<span class="ts">{timeLabel(t.answered_at)}</span>{/if}
	</div>
	<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
	<div class="answer" onclick={(e) => onAnswerClick(e, t)}>{@html answerHtml(t)}</div>

	{#if t.check?.unsupported?.length}
		{#if t.retrieval_mode === 'turbo'}
			<!-- Turbo mode keeps unsupported claims IN the answer above —
			     confirmed with the user: stripping would defeat the point of
			     a fast, general-knowledge answer. This list is a disclosure,
			     not a "here's what we removed" note — these sentences are
			     still sitting in the text the practitioner just read. -->
			<details class="unsupported-acc">
				<summary><Icon name="chevron" size={14} /> {t.check.unsupported.length} statement{t.check.unsupported.length === 1 ? '' : 's'} not confirmed in your library</summary>
				<ul>{#each t.check.unsupported as u}<li>{u}</li>{/each}</ul>
			</details>
		{:else}
			<!-- These are no longer in the answer above — app/main.py's
			     _strip_unsupported() cuts an unverified claim out of the text
			     rather than shipping it alongside this warning. Collapsed by
			     default, same treatment as Sources below — transparency about
			     what was removed shouldn't take up space unasked. -->
			<details class="unsupported-acc">
				<summary><Icon name="chevron" size={14} /> Removed — {t.check.unsupported.length} unverified claim{t.check.unsupported.length === 1 ? '' : 's'}</summary>
				<ul>{#each t.check.unsupported as u}<li>{u}</li>{/each}</ul>
			</details>
		{/if}
	{:else if t.retrieval_mode === 'turbo' && t.check?.note}
		<p class="hint turbo-no-match">{t.check.note}</p>
	{/if}

	{#if t.traversal}
		<!-- specs/v5 replaced the Librarian-picks-then-traverses pipeline
		     with graph traversal + per-hop pruning; this panel reads the
		     new result shape (seed_search/traversal) instead of the
		     retired `librarian` key. -->
		<details class="librarian">
			<summary>
				How it searched
				{#if t.seed_search}— seed query {JSON.stringify(t.seed_search.search_query)}, {t.seed_search.seed_count} seed node(s){/if},
				traversal reached depth {t.traversal.depth_reached} ({t.traversal.stopped_reason.replaceAll('_', ' ')})
			</summary>
			{#if t.step_times}
				<p class="hint">
					{#each Object.entries(t.step_times) as [agent, seconds]}
						{AGENT_LABELS[agent] ?? agent}: {seconds}s&nbsp;&nbsp;
					{/each}
				</p>
			{/if}
			{#if t.traversal.path?.length}
				<ul class="list">
					{#each t.traversal.path as p}
						<li>
							<Chip tone={p.relevant ? 'accent' : 'neutral'}>{p.relevant ? 'kept' : 'dropped'}</Chip>
							hop {p.hop} — {p.label}
							{#if p.reason}<span class="hint">— {p.reason}</span>{/if}
						</li>
					{/each}
				</ul>
			{/if}
		</details>
	{/if}

	{#if t.sources?.length}
		<!-- Closed by default — the answer + citation buttons already jump into
		     this list on click, so leaving it expanded for every turn was just
		     scroll noise most of the time. -->
		<details class="sources-acc">
			<summary><Icon name="chevron" size={14} /> Sources ({t.sources.length})</summary>
			<div class="sources">
				{#each t.sources as s (s.label)}
					<div class="source" id="source-{s.label}">
						<div class="sh">
							<Chip tone="accent">{s.label}</Chip> {s.title} <span class="hint">{s.locator}</span>
							{#if s.kind === 'chunk' && s.document_id}
								<!-- A new tab, not a navigation here — this chat stays put
								     (specs/v6.8/02). An entity-kind source has no single
								     document/location to open, so it gets no button. -->
								<button
									class="open-lib"
									onclick={() => openInLibrary(s)}
									title="Open in library"
									aria-label="Open {s.title} in the library"
								><Icon name="external-link" size={13} /></button>
							{/if}
						</div>
						<p class="snippet">{s.snippet}</p>
					</div>
				{/each}
			</div>
		</details>
	{/if}
{/snippet}

<div class="pane-tabs">
	<button type="button" class:on={activePane === 'sessions'} onclick={() => (activePane = 'sessions')}>Sessions</button>
	<button type="button" class:on={activePane === 'chat'} onclick={() => (activePane = 'chat')}>Chat</button>
	<button type="button" class:on={activePane === 'doc'} onclick={() => (activePane = 'doc')} disabled={!sessionId}>Document</button>
</div>

<div class="chat-shell" class:focus-mode={focusMode} class:sidebar-collapsed={sidebarCollapsed} class:doc-collapsed={docPaneCollapsed}>
	<aside class="cpane sidebar" class:active={activePane === 'sessions'}>
		<div class="sidebar-block">
			<div class="block-head"><Icon name="users" size={15} /><strong>Clients</strong></div>
			<div class="search-field">
				<Icon name="search" size={15} />
				<input type="search" placeholder="Search clients…" bind:value={clientSearch} disabled={asking} />
			</div>
			<ul class="clientlist">
				{#each filteredClients as c (c.id)}
					<li>
						<button class:on={clientId === c.id} disabled={asking} onclick={() => selectClient(c.id)}>{c.name}</button>
					</li>
				{:else}
					<li class="hint">No clients match.</li>
				{/each}
			</ul>
		</div>

		<div class="sidebar-block history-block">
			<div class="history-head">
				<div class="block-head"><Icon name="history" size={15} /><strong>History</strong></div>
				<button type="button" class="newchat" onclick={newChat} disabled={asking || !clientId || loadingSummary} title="New session">
					<Icon name="new-chat" size={15} />
					New session
				</button>
			</div>
			{#if sessions.length > 5}
				<div class="search-field">
					<Icon name="search" size={15} />
					<input type="search" placeholder="Search sessions…" bind:value={historySearch} disabled={asking} />
				</div>
			{/if}
			<ul class="historylist">
				{#each filteredSessions as s (s.id)}
					<li>
						<!-- Clicking a past session loads its full transcript and keeps
						     its session_id, so the next "Ask" continues it rather than
						     starting a new one — same continuation behavior the deep-link
						     from the client detail page already relied on. -->
						<button class:on={s.id === sessionId} disabled={asking} onclick={() => loadSession(s.id)}>
							<span class="cal" aria-hidden="true">
								<span class="cal-day">{calDay(s.started_at)}</span>
								<span class="cal-month">{calMonth(s.started_at)}</span>
							</span>
							<span class="hinfo">
								<span class="htitle">{s.title ?? s.last_question ?? 'Untitled'}</span>
								<span class="hint">{s.turns} turn{s.turns === 1 ? '' : 's'}</span>
							</span>
						</button>
					</li>
				{:else}
					<li class="hint">
						{#if loadingSessions}<Spinner size={12} /> Loading…
						{:else if sessions.length}No sessions match.
						{:else}No consultations yet.{/if}
					</li>
				{/each}
			</ul>
		</div>

		{#if selectedClient}
			<div class="sidebar-block patient-widget">
				<div class="block-head"><Icon name="user-card" size={15} /><strong>Client</strong></div>
				<p class="pname">{selectedClient.name}</p>
				<p class="hint"><Icon name="mail" size={13} />{selectedClient.email}</p>
				<dl>
					<div><dt><Icon name="calendar" size={13} /> DOB</dt><dd>{selectedClient.dob ?? '—'}</dd></div>
					<div><dt><Icon name="globe" size={13} /> Country</dt><dd>{selectedClient.country ?? '—'}</dd></div>
				</dl>
				<!-- Conditions/medications/labs shape every answer this pipeline
				     gives (app/patient/context.py) but are edited on the client's
				     own page, not here — this is a jump-to, not a duplicate form. -->
				<div class="widget-actions">
					<button type="button" class="quick-entry-btn" onclick={() => (quickEntryOpen = true)}>
						<Icon name="plus" size={13} /> Add Lab / Note
					</button>
					<a class="record-link" href="/practitioner/clients/{selectedClient.id}">Edit client record →</a>
				</div>
			</div>
		{/if}
	</aside>

	<section class="cpane chat-main" class:active={activePane === 'chat'}>
		<div class="chat-topbar">
			<button
				type="button"
				class="sidebar-collapse-btn"
				onclick={toggleSidebar}
				aria-expanded={!sidebarCollapsed}
				title={sidebarCollapsed ? 'Show clients & history' : 'Hide clients & history'}
			>
				<Icon name="chevron" size={14} />
				<span>{sidebarCollapsed ? 'Clients' : 'Hide clients'}</span>
			</button>
			{#if sidebarCollapsed && selectedClient}
				<span class="chat-topbar-client">{selectedClient.name}</span>
			{/if}
			<button
				type="button"
				class="sidebar-collapse-btn doc-collapse-btn"
				onclick={toggleDocPane}
				aria-expanded={!docPaneCollapsed}
				title={docPaneCollapsed ? 'Show Drafts & Client Record' : 'Hide Drafts & Client Record'}
			>
				<span>{docPaneCollapsed ? 'Drafts & Record' : 'Hide panel'}</span>
				<Icon name="chevron" size={14} />
			</button>
		</div>
		<div class="chat-thread" bind:this={threadEl}>
			{#if loadingHistory}
				<p class="hint empty">Loading this consultation…</p>
			{:else if !clientId}
				<div class="empty-state">
					<Icon name="users" size={28} />
					<p>Pick a client to continue</p>
					<p class="hint">Click a client below to start or resume a consultation in 1 click.</p>
					{#if (data.clients ?? []).length > 0}
						<div class="quick-clients">
							{#each (data.clients ?? []).slice(0, 8) as c (c.id)}
								<button type="button" class="quick-client-card" onclick={() => selectClient(c.id)}>
									<span class="qc-avatar">{(c.name ?? '?').charAt(0)}</span>
									<span class="qc-info">
										<strong>{c.name}</strong>
										<span>{c.email || 'No email'}</span>
									</span>
								</button>
							{/each}
						</div>
					{/if}
				</div>
			{:else}
				<div class="client-ctx-strip">
					<div class="ccs-top">
						<div class="ccs-who">
							<strong>{selectedClient?.name ?? 'Client'}</strong>
							{#if selectedClient?.dob}<span class="hint">DOB {selectedClient.dob}</span>{/if}
							{#if selectedClient?.country}<span class="hint">· {selectedClient.country}</span>{/if}
						</div>
						<a class="ccs-link" href="/practitioner/clients/{clientId}">Open Chart →</a>
					</div>
					{#if consultFlaggedMarkers.length || consultFlaggedHighlights.length}
						<div class="ccs-flags">
							{#each consultFlaggedMarkers.slice(0, 6) as m (m.id)}
								<button type="button" class="ccs-flag-chip" onclick={() => applyStarterPrompt(`Explain ${m.display_label} (${m.value ?? ''} ${m.unit ?? ''}) for this client and what functional interventions are indicated.`)}>
									{m.display_label}: <strong>{m.value ?? '—'} {m.unit ?? ''}</strong> ({m.flag})
								</button>
							{/each}
							{#if !consultFlaggedMarkers.length}
								{#each consultFlaggedHighlights.slice(0, 2) as h}
									<button type="button" class="ccs-flag-chip" onclick={() => applyStarterPrompt(`Address this finding from ${h.source}: ${h.text}`)}>
										{h.source}: {h.text.slice(0, 75)}{h.text.length > 75 ? '…' : ''}
									</button>
								{/each}
							{/if}
						</div>
					{/if}
				</div>
				{#if loadingSummary}
					<div class="briefing-loading" aria-live="polite">
						<Spinner size={18} />
						<div class="briefing-loading-text">
							<strong>Generating Opening Clinical Briefing…</strong>
							<span>{BRIEFING_MESSAGES[briefingStage]}</span>
						</div>
					</div>
				{:else if initialSummary}
					<div class="briefing-card" aria-label="AI Client Summary & Clinical History">
						<div class="briefing-head">
							<div class="briefing-title-group">
								<span class="briefing-badge-icon" aria-hidden="true"><Icon name="sparkles" size={16} /></span>
								<div>
									<h2 class="briefing-title">AI Client Summary & Clinical History</h2>
									<p class="briefing-subtitle">Opening briefing prepared strictly up until consultation point</p>
								</div>
							</div>
							<div class="briefing-actions">
								<Chip tone="accent">Consultation Start</Chip>
								{#if selectedClient}<Chip tone="neutral">{selectedClient.name}</Chip>{/if}
								<button
									type="button"
									class="briefing-toggle"
									onclick={() => (briefingOpen = !briefingOpen)}
									aria-expanded={briefingOpen}
								>
									<Icon name={briefingOpen ? 'chevron-up' : 'chevron-down'} size={13} />
									{briefingOpen ? 'Collapse' : 'Expand'}
								</button>
							</div>
						</div>
						{#if briefingOpen}
							<div class="briefing-content answer">
								{@html renderAnswerHtml(initialSummary)}
							</div>
						{/if}
					</div>
				{:else if !sessionId}
					<div class="empty-state">
						<Icon name="new-chat" size={28} />
						<p>No session started yet</p>
						<p class="hint">Start a new session to begin consulting {selectedClient?.name}, or pick a past one from History on the left.</p>
						<Button type="button" onclick={() => initSession(clientId)}>Start new session</Button>
					</div>
				{/if}

				{#if sessionId && !turns.length && !pendingQuestion && !loadingSummary}
					<div class="start-prompt">
						<p class="hint">Consultation session active. Ask a question about {selectedClient?.name} or pick a clinical starter:</p>
						<div class="starter-chips">
							{#each CONSULT_STARTERS as st}
								<button type="button" class="starter-chip" onclick={() => applyStarterPrompt(st.prompt)}>{st.label}</button>
							{/each}
						</div>
					</div>
				{/if}

				{#each turns as t, i (t.session_id ? `${t.session_id}-${i}` : i)}
					<div class="turn" data-turn={i}>
						<div class="bubble bubble-q">
							<p class="question">{t.question}</p>
							<div class="meta">
								{#if t.retrieval_mode}<span class="mode-tag">{MODE_LABELS[t.retrieval_mode] ?? t.retrieval_mode}</span>{/if}
								{#if t.asked_at}<span class="ts">{timeLabel(t.asked_at)}</span>{/if}
							</div>
						</div>
						<div class="bubble bubble-a">
							{@render turnView(t)}
							{#if t.retrieval_mode}<div class="meta"><span class="mode-tag">{MODE_LABELS[t.retrieval_mode] ?? t.retrieval_mode}</span></div>{/if}
						</div>
					</div>
				{/each}

				{#if pendingQuestion}
					<div class="turn">
						<div class="bubble bubble-q">
							<p class="question">{pendingQuestion}</p>
						</div>
						{#if steps.length}
							{@const s = steps[steps.length - 1]}
							<!-- One line, not a growing list — a finished step is
							     replaced by whatever's running next rather than
							     stacking underneath it (found live: the full
							     history of steps read as clutter while waiting). -->
							<div class="bubble bubble-a progress">
								<div class="step" class:done={s.status === 'done'} class:error={s.status === 'error'}>
									{#if s.status === 'running'}
										<span class="spin" aria-hidden="true"></span>
									{:else}
										<span class="dot" aria-hidden="true"></span>
									{/if}
									{AGENT_LABELS[s.agent] ?? s.agent}
									{#if s.status === 'done'}
										<Chip tone="neutral">{s.input_tokens}→{s.output_tokens} tok · {s.duration_s}s</Chip>
									{:else if s.status === 'error'}
										<span class="hint">failed</span>
									{:else}
										<span class="hint">{s.progress ?? 'running…'}</span>
									{/if}
								</div>
								{#if s.status === 'running' && (s.checking?.length || s.kept?.length)}
									{@const labels = s.checking ?? s.kept ?? []}
									{@const shown = labels.slice(0, 5)}
									<!-- Real source titles, not just a count — lets the
									     practitioner see what's actually being looked at
									     during a hop that can take 60-100s+, same spirit
									     as the thinking panel below. -->
									<p class="step-sources">
										{s.checking ? 'Checking: ' : 'Kept: '}{shown.join(', ')}{labels.length > shown.length ? `, +${labels.length - shown.length} more` : ''}
									</p>
								{/if}
							</div>
						{/if}
						{#if streamingThinking && !streamingAnswer}
							<!-- Raw chain-of-thought, shown only up to the moment real
							     answer text starts (see the answer_delta handler) —
							     unverified, never checked against evidence, never
							     part of the saved turn. Labeled plainly so it can
							     never be mistaken for the answer. -->
							<div class="bubble bubble-a thinking">
								<div class="thinking-label">
									<span class="spin" aria-hidden="true"></span>
									Thinking (unverified, not the final answer)
								</div>
								<div class="thinking-text">{streamingThinking}</div>
							</div>
						{/if}
						{#if streamingAnswer}
							<!-- The answer as it's actually being written — replaces
							     the "Answering…" dead air with real, growing content.
							     Provisional: the result event above still settles this
							     into `turns` with whatever text the Checker leaves. -->
							<div class="bubble bubble-a streaming">
								{@html renderAnswerHtml(streamingAnswer)}
							</div>
						{/if}
					</div>
				{/if}
			{/if}
		</div>

		<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
		<form class="composer" onsubmit={ask} onkeydown={(e) => {
			if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); ask(e); }
		}}>
			<div class="composer-row">
				<div class="mode-toggle" role="group" aria-label="Search mode">
					<button
						type="button" class:on={retrievalMode === 'general_lookup'} disabled={asking}
						onclick={() => (retrievalMode = 'general_lookup')} title="One fast similarity lookup — less thorough"
					><Icon name="bolt" size={14} /> General lookup</button>
					<button
						type="button" class:on={retrievalMode === 'deep_research'} disabled={asking}
						onclick={() => (retrievalMode = 'deep_research')} title="Thorough graph traversal — slower"
					><Icon name="book" size={14} /> Deep research</button>
					{#if data.profile?.turbo_mode_enabled}
						<!-- Unlocked by the Profile page's "Turbo mode (risky)"
						     toggle — this button only appears once a practitioner
						     has explicitly opted in there. -->
						<button
							type="button" class="turbo-btn" class:on={retrievalMode === 'turbo'} disabled={asking}
							onclick={() => (retrievalMode = 'turbo')}
							title="Answers from general knowledge first, checks your library afterward — risky, unverified until after you see it"
						><Icon name="bolt" size={14} /> Turbo (risky)</button>
					{/if}
				</div>
				<div class="scope-picker" role="group" aria-label="Library scope">
					<select bind:value={scopeFolder} disabled={asking} title="Restrict every retrieval path to this library folder — a hard filter, same as the grade threshold.">
						<option value="">All folders</option>
						{#each scopeFolders as f}<option value={f}>{f}</option>{/each}
					</select>
					<select bind:value={scopeTopic} disabled={asking} title="Restrict every retrieval path to this tag — a hard filter, same as the grade threshold.">
						<option value="">All tags</option>
						{#each scopeTopics as t}<option value={t}>{t}</option>{/each}
					</select>
				</div>
			</div>
			<ImagePreviewStrip bind:images={consultImages} disabled={asking} />
			<!-- svelte-ignore a11y_no_static_element_interactions -->
			<div class="composer-row input-row" onpaste={onConsultPaste}>
				<TextField label="Question" type="textarea" bind:value={question} disabled={!clientId} placeholder="Message or paste an image (Ctrl/⌘+V)…" />
				<input bind:this={consultFileEl} type="file" accept=".pdf,.docx,.txt,.md,.csv,image/*" multiple hidden onchange={onConsultPickFiles} />
				<button type="button" class="consult-attach-btn" disabled={!clientId || asking || uploadingConsultDoc}
					onclick={() => consultFileEl?.click()} title="Upload document (auto-routed to Client Record or Library) or attach image">
					{#if uploadingConsultDoc}<Spinner size={14} />{:else}<Icon name="upload" size={14} />{/if}
				</button>
				<Button type="submit" loading={asking} disabled={!clientId || (!question.trim() && consultImages.length === 0)}>{#if !asking}<Icon name="send" size={15} />{/if} Send</Button>
			</div>
		</form>
	</section>

	<aside class="cpane doc" class:active={activePane === 'doc'}>
		<div class="right-tabs">
			<button type="button" class:on={rightTab === 'drafts'} onclick={() => (rightTab = 'drafts')}>
				Drafts
			</button>
			<button type="button" class:on={rightTab === 'record'} onclick={() => { rightTab = 'record'; loadClientRecord(clientId); }} disabled={!clientId}>
				Chart &amp; Markers ({clientRecord.entries.length})
			</button>
		</div>

		{#if rightTab === 'record'}
			<div class="record-drawer">
				{#if !clientId}
					<p class="hint">Select a client to view their clinical record.</p>
				{:else if loadingRecord}
					<p class="hint"><Spinner size={14} /> Loading client record…</p>
				{:else}
					<div class="rec-head">
						<strong>{selectedClient?.name ?? 'Client'}&rsquo;s Chart</strong>
						<button type="button" class="quick-entry-btn" onclick={() => (quickEntryOpen = true)}>
							<Icon name="plus" size={12} /> Add
						</button>
					</div>

					{#if consultFlaggedMarkers.length}
						<div class="rec-section">
							<h4>Flagged Functional Markers ({consultFlaggedMarkers.length})</h4>
							<ul class="rec-list">
								{#each consultFlaggedMarkers as m (m.id)}
									<li>
										<div class="rec-row-top">
											<strong>{m.display_label}</strong>
											<Chip tone="warn">{m.flag}</Chip>
										</div>
										<div class="hint">{m.value ?? '—'} {m.unit ?? ''} {#if m.reference_range}(Ref: {m.reference_range}){/if}</div>
									</li>
								{/each}
							</ul>
						</div>
					{/if}

					{#if consultFlaggedHighlights.length}
						<div class="rec-section">
							<h4>Key Lab &amp; File Findings ({consultFlaggedHighlights.length})</h4>
							<ul class="rec-list">
								{#each consultFlaggedHighlights.slice(0, 6) as h}
									<li>
										<div class="rec-row-top">
											<Chip tone="warn">Flagged</Chip>
											<span class="hint">{h.source}</span>
										</div>
										<div class="rec-md">{h.text}</div>
									</li>
								{/each}
							</ul>
						</div>
					{/if}

					<div class="rec-section">
						<h4>Entries &amp; Labs ({clientRecord.entries.length})</h4>
						{#if clientRecord.entries.length === 0}
							<p class="hint">No record entries yet. Click + Add to log a lab, condition, medication, or note.</p>
						{:else}
							<ul class="rec-list">
								{#each clientRecord.entries as entry (entry.id)}
									<li>
										<div class="rec-row-top">
											<Chip tone="neutral">{entry.kind}</Chip>
											<span class="hint">{(entry.recorded_at ?? entry.created_at ?? '').slice(0, 10)}</span>
										</div>
										<div class="rec-md answer">{@html renderAnswerHtml(formatClientRecordMarkdown(entry.file?.ai_summary || entry.summary || entry.content || ''))}</div>
									</li>
								{/each}
							</ul>
						{/if}
					</div>
				{/if}
			</div>
		{:else if sessionId}
			<DocumentPane
				{clientId} {sessionId} bind:kind={docKind} {documents} {turns}
				autoDrafting={autoRedrafting[docKind]}
				bind:focusMode bind:dirty={docDirty}
				logoUrl={data.profile?.logo_path ?? null}
				practitionerName={data.profile?.name ?? ''}
				practitionerLocation={(data.profile?.specialties ?? []).join(', ')}
				onFlashTurn={flashTurn}
			/>
		{:else}
			<div class="doc-empty"><p class="hint">Start a consultation to draft a document.</p></div>
		{/if}
	</aside>
</div>

<Dialog bind:open={quickEntryOpen} title="Add to {selectedClient?.name ?? 'client'}'s record">
	<form onsubmit={saveQuickEntry} class="quick-entry-form">
		<label class="qe-label">
			<span>Entry type</span>
			<select bind:value={quickEntryKind}>
				<option value="lab">Lab / Biomarker</option>
				<option value="condition">Condition</option>
				<option value="medication">Medication / Supplement</option>
				<option value="note">Clinical Note</option>
			</select>
		</label>
		<label class="qe-label">
			<span>Details</span>
			<textarea
				rows="3"
				bind:value={quickEntryContent}
				placeholder="e.g. Ferritin 18 ng/mL, TSH 3.8 mIU/L"
				required
			></textarea>
		</label>
	</form>
	{#snippet footer()}
		<Button variant="ghost" onclick={() => (quickEntryOpen = false)}>Cancel</Button>
		<Button variant="filled" onclick={saveQuickEntry} loading={savingQuickEntry}>Save to record</Button>
	{/snippet}
</Dialog>

<style>
	.client-ctx-strip {
		padding: .6rem .85rem; margin-bottom: .75rem; border: 1px solid var(--line);
		border-radius: var(--r); background: var(--panel-2); display: grid; gap: .4rem;
	}
	.ccs-top { display: flex; align-items: center; justify-content: space-between; gap: .5rem; flex-wrap: wrap; }
	.ccs-who { display: flex; align-items: center; gap: .45rem; flex-wrap: wrap; font-size: var(--text-xs); }
	.ccs-link { font-size: var(--text-xs); font-weight: 650; color: var(--accent-ink); text-decoration: none; }
	.ccs-link:hover { text-decoration: underline; }
	.ccs-flags { display: flex; flex-wrap: wrap; gap: .35rem; }
	.ccs-flag-chip {
		border: 1px solid color-mix(in srgb, var(--danger) 30%, var(--line));
		background: color-mix(in srgb, var(--danger-soft) 50%, var(--panel));
		color: var(--ink); border-radius: 999px; padding: .2rem .6rem; font: inherit;
		font-size: .72rem; cursor: pointer; text-align: left;
	}
	.ccs-flag-chip:hover { border-color: var(--danger); }
	.starter-chips { display: flex; flex-wrap: wrap; gap: .4rem; margin-top: .5rem; }
	.starter-chip {
		border: 1px solid var(--line); background: var(--panel); color: var(--ink-2);
		border-radius: 999px; padding: .35rem .75rem; font: inherit; font-size: var(--text-xs);
		font-weight: 600; cursor: pointer;
	}
	.starter-chip:hover { border-color: var(--accent); color: var(--accent-ink); }
	/* Consult Draft Editor: a third column, the document pane, alongside
	   the pre-existing sidebar + chat. 230px / flexible / 420px, same
	   min-width:0 discipline as the two columns already had. */
	.chat-shell {
		display: grid; grid-template-columns: 230px minmax(0, 1fr) minmax(0, 420px); gap: var(--space-5);
		height: calc(100dvh - var(--space-6) * 2);
	}
	.widget-actions { display: flex; flex-direction: column; gap: .45rem; margin-top: .55rem; }
	.quick-entry-btn {
		display: inline-flex; align-items: center; gap: .35rem; padding: .38rem .65rem;
		border-radius: 7px; border: 1px solid var(--line); background: var(--panel);
		color: var(--ink); font-size: var(--text-xs); font-weight: 600; cursor: pointer;
	}
	.quick-entry-btn:hover { border-color: var(--accent-ink); color: var(--accent-ink); }
	.quick-clients {
		display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
		gap: .55rem; width: 100%; max-width: 520px; margin-top: .85rem;
	}
	.quick-client-card {
		display: flex; align-items: center; gap: .6rem; padding: .6rem .75rem;
		border-radius: 10px; border: 1px solid var(--line); background: var(--panel);
		cursor: pointer; text-align: left; transition: border-color .12s, background .12s;
	}
	.quick-client-card:hover { border-color: var(--accent-ink); background: var(--panel-2); }
	.qc-avatar {
		width: 30px; height: 30px; border-radius: 999px; background: var(--accent-soft, #eef2ff);
		color: var(--accent-ink); font-weight: 700; display: grid; place-items: center; flex-shrink: 0;
	}
	.qc-info { display: flex; flex-direction: column; min-width: 0; }
	.qc-info strong { font-size: var(--text-sm); color: var(--ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
	.qc-info span { font-size: var(--text-xs); color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
	.quick-entry-form { display: flex; flex-direction: column; gap: .8rem; }
	.qe-label { display: flex; flex-direction: column; gap: .3rem; font-size: var(--text-sm); font-weight: 600; color: var(--ink); }
	.qe-label select, .qe-label textarea {
		font: inherit; font-weight: 400; padding: .5rem .65rem; border-radius: 8px;
		border: 1px solid var(--line); background: var(--panel); color: var(--ink);
	}
	.right-tabs {
		display: flex; gap: .35rem; padding: .45rem .65rem; border-bottom: 1px solid var(--line);
		background: var(--panel); flex-shrink: 0;
	}
	.right-tabs button {
		flex: 1; padding: .38rem .6rem; border-radius: 7px; border: 1px solid transparent;
		background: transparent; color: var(--muted); font-size: var(--text-xs); font-weight: 600; cursor: pointer;
	}
	.right-tabs button.on { background: var(--accent-soft, #eef2ff); color: var(--accent-ink); border-color: color-mix(in srgb, var(--accent) 25%, transparent); }
	.right-tabs button:disabled { opacity: .45; cursor: not-allowed; }
	.record-drawer { padding: .85rem; overflow-y: auto; flex: 1; display: flex; flex-direction: column; gap: .85rem; }
	.rec-head { display: flex; align-items: center; justify-content: space-between; gap: .5rem; }
	.rec-section h4 { margin: 0 0 .45rem; font-size: var(--text-xs); text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
	.rec-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: .45rem; }
	.rec-list li { padding: .55rem .65rem; border-radius: 8px; border: 1px solid var(--line); background: var(--panel); }
	.rec-row-top { display: flex; align-items: center; justify-content: space-between; margin-bottom: .25rem; }
	.rec-md { font-size: var(--text-xs); color: var(--ink); line-height: 1.5; min-width: 0; }
	.rec-md :global(h4) { font-size: 12px; font-weight: 700; color: var(--ink); margin: .45rem 0 .2rem; }
	.rec-md :global(p) { margin: .3rem 0; }
	.rec-md :global(ul), .rec-md :global(ol) { margin: .25rem 0; padding-left: 1.15rem; }
	.rec-md :global(table) {
		display: block; overflow-x: auto; max-width: 100%; border-collapse: collapse;
		margin: .4rem 0; font-size: 11px;
	}
	.rec-md :global(th), .rec-md :global(td) {
		border: 1px solid var(--line); padding: .3rem .45rem; text-align: left; vertical-align: top;
	}
	.rec-md :global(th) { background: var(--panel-2); font-weight: 650; }
	/* Focus mode: sessions + chat collapse to make room for a long client
	   report — kept in the DOM (not unmounted) so chat state survives
	   toggling back out (ux-implementation-spec.md#2). */
	.chat-shell.focus-mode {
		grid-template-columns: 0px 0px minmax(0, 1fr);
	}
	.chat-shell.sidebar-collapsed:not(.focus-mode) {
		grid-template-columns: minmax(0, 1fr) minmax(0, 480px);
	}
	.chat-shell.sidebar-collapsed:not(.focus-mode) > .sidebar {
		display: none;
	}
	.chat-shell.doc-collapsed:not(.focus-mode) {
		grid-template-columns: 230px minmax(0, 1fr);
	}
	.chat-shell.sidebar-collapsed.doc-collapsed:not(.focus-mode) {
		grid-template-columns: minmax(0, 1fr);
	}
	.chat-shell.doc-collapsed:not(.focus-mode) > .doc {
		display: none;
	}
	.doc-collapse-btn { margin-left: auto; }
	.doc-collapse-btn :global(svg) { transform: rotate(-90deg); transition: transform .15s; }
	.chat-shell.doc-collapsed .doc-collapse-btn :global(svg) { transform: rotate(90deg); }
	.chat-topbar {
		flex: none; display: flex; align-items: center; gap: .6rem;
		padding: .45rem var(--space-4); border-bottom: 1px solid var(--line);
		background: var(--panel);
	}
	.sidebar-collapse-btn {
		display: inline-flex; align-items: center; gap: .35rem;
		padding: .28rem .6rem; border-radius: 7px; border: 1px solid var(--line);
		background: var(--panel-2); color: var(--ink); font: inherit; font-size: var(--text-xs); font-weight: 600;
		cursor: pointer; transition: border-color .12s, color .12s;
	}
	.sidebar-collapse-btn:hover { border-color: var(--accent-ink); color: var(--accent-ink); }
	.sidebar-collapse-btn :global(svg) { transform: rotate(90deg); transition: transform .15s; }
	.chat-shell.sidebar-collapsed .sidebar-collapse-btn :global(svg) { transform: rotate(-90deg); }
	.chat-topbar-client { font-size: var(--text-xs); font-weight: 650; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
	.chat-shell.focus-mode > .sidebar,
	.chat-shell.focus-mode > .chat-main {
		overflow: hidden; opacity: 0; pointer-events: none;
	}
	.pane-tabs { display: none; }

	/* ── Sidebar ─────────────────────────────────────────────────────── */
	/* min-width: 0 on every grid/flex item below is load-bearing, not
	   defensive boilerplate — grid/flex items default to min-width: auto,
	   which lets a long unbroken title/date string force its column wider
	   than the fixed 18rem track instead of respecting it, pushing the
	   whole sidebar into the chat column next to it (found live: the
	   composer rendered overlapping the history list). */
	.sidebar { display: grid; grid-template-rows: auto 1fr auto; gap: var(--space-4); min-height: 0; min-width: 0; }
	.sidebar-block {
		min-width: 0;
		background: var(--panel-2); border: 1px solid var(--line); border-radius: var(--r-lg);
		padding: var(--space-3); display: flex; flex-direction: column; gap: .5rem; min-height: 0;
	}
	.search-field {
		display: flex; align-items: center; gap: .4rem; padding: .4rem .6rem;
		background: var(--panel); border: 1px solid var(--line-2); border-radius: var(--r); color: var(--muted);
	}
	.search-field input {
		border: none; background: none; flex: 1; font: inherit; color: var(--ink); min-width: 0;
	}
	.search-field input:focus { outline: none; }
	.search-field :global(svg) { flex: none; }

	.block-head { display: flex; align-items: center; gap: .4rem; color: var(--muted); }
	.block-head strong { color: var(--ink); font-size: var(--text-sm); }

	.clientlist, .historylist { list-style: none; margin: 0; padding: 0; display: grid; gap: .2rem; overflow-y: auto; }
	/* ~5 rows visible, the rest scroll — a growing client roster shouldn't
	   push the patient widget and history rail off-screen. */
	.clientlist { max-height: 12rem; }
	.clientlist button {
		width: 100%; text-align: left; border: none; background: none; padding: .5rem .6rem;
		border-radius: var(--r); cursor: pointer; font: inherit;
	}
	.clientlist button.on { background: var(--accent-soft); color: var(--accent-ink); font-weight: 650; }
	.clientlist button:disabled { opacity: .5; cursor: not-allowed; }
	.clientlist li.hint, .historylist li.hint { padding: .4rem .6rem; }

	.pname { margin: 0; font-weight: 650; font-size: var(--text-base); }
	.patient-widget .hint { margin: 0; display: flex; align-items: center; gap: .35rem; }
	.patient-widget dl { margin: .3rem 0 0; display: grid; gap: .3rem; font-size: var(--text-sm); }
	.patient-widget dl div { display: flex; justify-content: space-between; align-items: center; gap: .5rem; }
	.patient-widget dt { display: flex; align-items: center; gap: .35rem; color: var(--muted); }
	.patient-widget dd { margin: 0; font-weight: 550; }
	.record-link { display: inline-block; margin-top: var(--space-3); font-size: var(--text-sm); font-weight: 600; }

	.history-block { flex: 1 1 auto; }
	.history-head { display: flex; align-items: center; justify-content: space-between; }
	.newchat {
		display: inline-flex; align-items: center; gap: .3rem;
		padding: .3rem .6rem; border-radius: var(--r); border: 1px solid var(--line-2);
		background: var(--panel); color: var(--accent-ink); cursor: pointer; font-size: var(--text-xs); font-weight: 650;
	}
	.newchat:hover:not(:disabled) { background: var(--accent-soft); }
	.newchat:disabled { opacity: .5; cursor: not-allowed; }
	.historylist button {
		width: 100%; min-width: 0; box-sizing: border-box; text-align: left; border: none; background: none;
		padding: .4rem .5rem; border-radius: var(--r); cursor: pointer; font: inherit;
		display: flex; align-items: center; gap: .55rem;
	}
	.historylist button.on { background: var(--accent-soft); }
	.historylist button:disabled { opacity: .6; cursor: not-allowed; }
	/* A calendar-app-icon-style date badge (think the iOS Calendar app: a
	   rounded square, a big bold date number, a short label) — the date on
	   a session is scannable at a glance without reading its title. Day on
	   top and big, 3-letter month underneath, every history row. */
	.cal {
		flex: none; width: 2.6rem; height: 2.6rem;
		display: flex; flex-direction: column; align-items: center; justify-content: center;
		border-radius: .65rem; background: var(--panel);
	}
	.cal-day { font-size: 1.3rem; font-weight: 800; line-height: 1; color: var(--accent); }
	.cal-month {
		font-size: .6rem; font-weight: 700; letter-spacing: .04em;
		color: var(--muted); margin-top: .1rem;
	}
	.hinfo { min-width: 0; display: flex; flex-direction: column; gap: .1rem; }
	.htitle {
		font-size: var(--text-sm); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
	}

	/* ── Chat column ─────────────────────────────────────────────────── */
	.chat-main {
		display: flex; flex-direction: column; min-height: 0; min-width: 0; overflow: hidden;
		background: var(--panel-2); border: 1px solid var(--line); border-radius: var(--r-lg);
	}
	.chat-thread { flex: 1 1 auto; overflow-y: auto; padding: var(--space-5); display: grid; gap: var(--space-4); align-content: start; }

	/* ── Document pane (Consult Draft Editor) ───────────────────────────── */
	.doc {
		display: flex; flex-direction: column; min-height: 0; min-width: 0;
		background: var(--panel); border: 1px solid var(--line); border-radius: var(--r-lg); overflow: hidden;
	}
	.doc-empty { display: flex; align-items: center; justify-content: center; height: 100%; padding: var(--space-5); }
	/* The citation ↔ chat-turn interaction's visible half — a brief
	   highlight so the practitioner can tell which turn a click landed on. */
	.turn:global(.flash) { background: var(--accent-soft); border-radius: var(--r-lg); transition: background var(--dur) var(--ease); }
	.empty { text-align: center; margin-top: var(--space-6); }
	.empty-state {
		display: flex; flex-direction: column; align-items: center; gap: .4rem;
		margin: var(--space-7) auto 0; color: var(--muted); text-align: center; max-width: 22rem;
	}
	.empty-state p { margin: 0; }
	.empty-state p:first-of-type { color: var(--ink); font-weight: 650; font-size: var(--text-base); }

	/* ── Consultation Opening AI Briefing Card ────────────────────────── */
	.briefing-card {
		background: linear-gradient(180deg, var(--panel) 0%, var(--panel-2) 100%);
		border: 1px solid var(--line);
		border-left: 4px solid var(--accent);
		border-radius: var(--r-lg);
		padding: var(--space-4);
		display: grid;
		gap: var(--space-3);
	}
	.briefing-head {
		display: flex;
		align-items: flex-start;
		justify-content: space-between;
		gap: var(--space-3);
		flex-wrap: wrap;
	}
	.briefing-title-group {
		display: flex;
		align-items: flex-start;
		gap: .6rem;
		min-width: 0;
	}
	.briefing-badge-icon {
		display: inline-flex;
		align-items: center;
		justify-content: center;
		width: 2rem;
		height: 2rem;
		border-radius: var(--r);
		background: var(--accent-soft);
		color: var(--accent-ink);
		flex: none;
		margin-top: .1rem;
	}
	.briefing-title {
		margin: 0;
		font-size: var(--text-base);
		font-weight: 700;
		color: var(--ink);
		line-height: 1.3;
	}
	.briefing-subtitle {
		margin: .15rem 0 0;
		font-size: var(--text-xs);
		color: var(--muted);
	}
	.briefing-actions {
		display: flex;
		align-items: center;
		gap: .5rem;
	}
	.briefing-toggle {
		display: inline-flex;
		align-items: center;
		gap: .3rem;
		border: 1px solid var(--line-2);
		background: var(--panel);
		color: var(--muted);
		padding: .25rem .55rem;
		border-radius: var(--r);
		font-size: var(--text-xs);
		font-weight: 600;
		cursor: pointer;
		white-space: nowrap;
		flex-shrink: 0;
		transition: background var(--dur), color var(--dur);
	}
	.briefing-toggle:hover {
		background: var(--accent-soft);
		color: var(--accent-ink);
	}
	.briefing-content {
		border-top: 1px solid var(--line);
		padding-top: var(--space-3);
		font-size: var(--text-sm);
	}
	.briefing-loading {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		padding: var(--space-4);
		background: var(--panel);
		border: 1px dashed var(--line);
		border-radius: var(--r-lg);
		color: var(--ink-2);
	}
	.briefing-loading-text {
		display: flex;
		flex-direction: column;
		gap: .2rem;
		font-size: var(--text-sm);
	}
	.briefing-loading-text strong {
		color: var(--accent);
		font-size: var(--text-sm);
	}
	.briefing-loading-text span {
		color: var(--muted);
		font-size: var(--text-xs);
	}
	.start-prompt {
		text-align: center;
		padding: var(--space-3);
		background: var(--panel);
		border-radius: var(--r);
		border: 1px solid var(--line-2);
	}
	.start-prompt .hint {
		margin: 0;
	}

	.turn { display: grid; gap: .4rem; }
	.bubble { border-radius: var(--r-lg); padding: var(--space-3) var(--space-4); max-width: 85%; }
	.bubble-q { justify-self: end; background: var(--accent); color: #fff; border-bottom-right-radius: 4px; }
	.bubble-a { justify-self: start; background: var(--panel); border: 1px solid var(--line); border-bottom-left-radius: 4px; max-width: 100%; }
	.question { margin: 0; white-space: pre-wrap; }
	.ts { font-size: var(--text-xs); color: var(--muted); white-space: nowrap; }
	/* Small label row under each bubble — which mode answered this turn,
	   plus a timestamp on the question side — not part of the message
	   content itself. */
	.meta { display: flex; align-items: center; gap: .5rem; margin-top: .4rem; }
	.bubble-q .meta { color: rgba(255, 255, 255, .75); }
	.bubble-a > .meta { margin-top: var(--space-3); padding-top: var(--space-2); border-top: 1px solid var(--line); }
	.mode-tag {
		font-size: var(--text-xs); font-weight: 650; letter-spacing: .03em;
		color: var(--muted);
	}
	.bubble-q .mode-tag { color: rgba(255, 255, 255, .85); }
	.rh { display: flex; align-items: center; gap: .5rem; margin-bottom: var(--space-2); }
	.rh .ts { margin-left: auto; }
	.answer { color: var(--ink-2); }
	.answer :global(p) { margin: 0 0 .6em; }
	.answer :global(p:last-child) { margin-bottom: 0; }
	.answer :global(ul), .answer :global(ol) { margin: 0 0 .6em; padding-left: 1.2rem; }
	.answer :global(h2) { font-size: var(--text-sm); letter-spacing: .03em; color: var(--muted); margin: 1em 0 .4em; }
	.answer :global(h2:first-child) { margin-top: 0; }
	.answer :global(code) { background: var(--panel-2); padding: .1em .3em; border-radius: 4px; font-size: .9em; }
	/* Superscript, not inline-sized — an academic-paper-style citation
	   marker (number + a short title snippet), not a full-size inline
	   token, so it reads as a reference rather than part of the sentence. */
	.answer :global(sup) { line-height: 0; }
	.answer :global(.cite) {
		font: inherit; font-weight: 650; color: var(--accent-ink); background: var(--accent-soft);
		border: none; border-radius: 4px; padding: 0 .25rem; cursor: pointer; white-space: nowrap;
	}
	.unsupported-acc { margin-top: var(--space-3); font-size: var(--text-sm); color: var(--warn); }
	.unsupported-acc summary {
		cursor: pointer; font-weight: 600; list-style: none;
		display: inline-flex; align-items: center; gap: .3rem;
	}
	.unsupported-acc summary::-webkit-details-marker { display: none; }
	.unsupported-acc summary :global(svg) { transition: transform .15s var(--ease); }
	.unsupported-acc[open] summary :global(svg) { transform: rotate(90deg); }
	.unsupported-acc ul { margin: .3rem 0 0; padding: var(--space-3); padding-left: 1.6rem; border-radius: var(--r); background: var(--warn-soft); }
	.librarian { margin-top: var(--space-4); font-size: var(--text-sm); }
	.librarian summary { cursor: pointer; color: var(--muted); font-weight: 600; }

	/* Sources: closed by default, chevron rotates open — the native
	   <details> marker is suppressed in favor of the Icon so the rotation
	   is consistent across browsers. */
	.searched-acc { position: relative; display: inline-block; }
	.searched-acc summary { cursor: pointer; list-style: none; }
	.searched-acc summary::-webkit-details-marker { display: none; }
	.searched-list {
		position: absolute; top: calc(100% + .3rem); left: 0; z-index: 5;
		margin: 0; padding: var(--space-3); display: grid; gap: .4rem;
		border: 1px solid var(--line); border-radius: var(--r); background: var(--panel);
		box-shadow: 0 4px 16px rgba(0, 0, 0, .1);
		font-size: var(--text-sm); list-style: none; min-width: 16rem; max-width: 22rem;
	}
	.searched-list li { display: flex; align-items: center; gap: .5rem; }
	.searched-title {
		border: none; background: none; padding: 0; font: inherit; color: var(--ink); cursor: pointer; text-align: left;
	}
	button.searched-title:hover { color: var(--accent); text-decoration: underline; }
	.sources-acc { margin-top: var(--space-4); font-size: var(--text-sm); }
	.sources-acc summary {
		cursor: pointer; color: var(--muted); font-weight: 600; list-style: none;
		display: inline-flex; align-items: center; gap: .3rem;
	}
	.sources-acc summary::-webkit-details-marker { display: none; }
	.sources-acc summary :global(svg) { transition: transform .15s var(--ease); }
	.sources-acc[open] summary :global(svg) { transform: rotate(90deg); }
	.sources { margin-top: var(--space-3); display: grid; gap: var(--space-3); }
	.source { padding: var(--space-3); border: 1px solid var(--line); border-radius: var(--r); }
	.sh { display: flex; align-items: center; gap: .4rem; font-weight: 600; font-size: var(--text-sm); }
	.open-lib {
		margin-left: auto; border: none; background: none; color: var(--muted); cursor: pointer;
		display: inline-flex; padding: .2rem; border-radius: var(--r);
	}
	.open-lib:hover { color: var(--accent); background: var(--panel-2); }
	.snippet { margin: .3rem 0 0; font-size: var(--text-sm); color: var(--muted); }
	.list { margin: .3rem 0 0; padding-left: 1.1rem; font-size: var(--text-sm); }

	.progress { display: grid; gap: .4rem; }
	.step { display: flex; align-items: center; gap: .5rem; font-size: var(--text-sm); }
	.step .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--warn); animation: breathe 1s ease-in-out infinite; }
	.step .spin {
		width: .8rem; height: .8rem; border-radius: 50%; border: 2px solid var(--warn);
		border-top-color: transparent; animation: spin .7s linear infinite; flex: none;
	}
	.step.done .dot { background: var(--ok); animation: none; }
	.step.error .dot { background: var(--danger); animation: none; }
	.step.error .hint { color: var(--danger); }
	@keyframes spin { to { transform: rotate(360deg); } }
	.step-sources {
		margin: .2rem 0 0 1.3rem; font-size: var(--text-xs); color: var(--muted);
		overflow-wrap: break-word;
	}

	/* Raw chain-of-thought — deliberately distinct from .bubble-a.streaming
	   (dashed border, muted/italic text, warn-tinted label) so it can never
	   be mistaken for the answer it precedes. */
	.bubble-a.thinking { border-style: dashed; border-color: var(--line-2); }
	.thinking-label {
		display: flex; align-items: center; gap: .4rem; font-size: var(--text-xs);
		font-weight: 600; color: var(--warn); margin-bottom: var(--space-2);
	}
	.thinking-label .spin {
		width: .7rem; height: .7rem; border-radius: 50%; border: 2px solid var(--warn);
		border-top-color: transparent; animation: spin .7s linear infinite; flex: none;
	}
	.thinking-text {
		font-size: var(--text-sm); font-style: italic; color: var(--muted);
		white-space: pre-wrap; max-height: 10rem; overflow-y: auto;
	}

	/* ── Composer, pinned to the bottom of the chat column ──────────── */
	.composer {
		flex: none; border-top: 1px solid var(--line); padding: var(--space-3) var(--space-4) var(--space-4);
		display: grid; grid-template-columns: minmax(0, 1fr); gap: .4rem; min-width: 0;
	}
	.composer-row { display: flex; align-items: center; flex-wrap: wrap; gap: .4rem var(--space-3); min-width: 0; }
	.composer-row.input-row { align-items: flex-end; flex-wrap: nowrap; }
	.composer-row :global(.field) { flex: 1 1 0%; min-width: 0; }
	.input-row :global(textarea) { width: 100%; min-width: 0; box-sizing: border-box; min-height: 2.75rem; max-height: 10rem; }
	.consult-attach-btn {
		display: inline-flex; align-items: center; justify-content: center;
		min-height: var(--tap-min); width: var(--tap-min); flex-shrink: 0;
		border: 1px solid var(--line-2); border-radius: var(--r);
		background: var(--panel); color: var(--ink-2); cursor: pointer;
	}
	.consult-attach-btn:hover:not(:disabled) { border-color: var(--accent); color: var(--ink); }
	.consult-attach-btn:disabled { opacity: .45; cursor: not-allowed; }
	/* The field labels stay for screen readers, but a chat composer showing
	   "Question"/"Mode" above each control reads as a form, not a chat box —
	   visually hidden, same technique as a standard sr-only utility. */
	.composer :global(.field label) {
		position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
		overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
	}

	.mode-toggle {
		display: inline-flex; flex-wrap: nowrap; border: 1px solid var(--line-2); border-radius: var(--r); padding: .15rem;
		background: var(--panel); gap: .15rem; max-width: 100%; overflow-x: auto; scrollbar-width: none;
	}
	.mode-toggle button {
		display: inline-flex; align-items: center; gap: .35rem;
		border: none; background: none; padding: .35rem .8rem; border-radius: var(--r); cursor: pointer;
		font: inherit; font-size: var(--text-sm); font-weight: 600; color: var(--muted);
		white-space: nowrap; flex-shrink: 0;
	}
	.mode-toggle button.on { background: var(--accent); color: #fff; }
	.mode-toggle button:disabled { opacity: .6; cursor: not-allowed; }
	.mode-toggle button.turbo-btn.on { background: var(--warn); color: #fff; }

	.turbo-banner {
		display: flex; align-items: center; gap: .4rem; font-size: var(--text-xs); font-weight: 650;
		color: var(--warn); background: var(--warn-soft); border-radius: var(--r); padding: .4rem .7rem;
		margin-bottom: .5rem; width: fit-content;
	}
	.turbo-no-match { color: var(--warn); margin-top: .4rem; }

	.scope-picker { display: inline-flex; flex-wrap: wrap; gap: .4rem; min-width: 0; max-width: 100%; }
	.scope-picker select {
		border: 1px solid var(--line-2); border-radius: var(--r); background: var(--panel);
		padding: .35rem .6rem; font: inherit; font-size: var(--text-sm); color: var(--text);
		min-width: 0; max-width: 12rem; text-overflow: ellipsis;
	}
	.scope-picker select:disabled { opacity: .6; cursor: not-allowed; }

	/* Below 980px there's only room for one of the three panes at a time —
	   a Sessions/Chat/Document tab row switches which `.cpane` is
	   visible, and the sidebar becomes a slide-over rather than its own
	   stacked block, confirmed against the design mockup
	   (https://claude.ai/artifact/8xtmfkBF3k4PEsQ8GyWz8G) before this was built. */
	@media (max-width: 980px) {
		.pane-tabs {
			display: flex; gap: .3rem; margin-bottom: var(--space-3);
			border: 1px solid var(--line-2); border-radius: var(--r); padding: .15rem; background: var(--panel);
		}
		.pane-tabs button {
			flex: 1; border: none; background: none; padding: .4rem .6rem; border-radius: var(--r);
			font: inherit; font-size: var(--text-sm); font-weight: 650; color: var(--muted); cursor: pointer;
		}
		.pane-tabs button.on { background: var(--accent); color: #fff; }
		.pane-tabs button:disabled { opacity: .5; cursor: not-allowed; }

		.chat-shell { grid-template-columns: 1fr; height: 75dvh; min-height: 480px; gap: 0; position: relative; }
		.chat-shell.sidebar-collapsed:not(.focus-mode),
		.chat-shell.doc-collapsed:not(.focus-mode),
		.chat-shell.sidebar-collapsed.doc-collapsed:not(.focus-mode) { grid-template-columns: 1fr; }
		.chat-shell.doc-collapsed:not(.focus-mode) > .doc { display: flex; }
		.chat-topbar { display: none; }
		.cpane { display: none; }
		.cpane.active { display: flex; }
		.cpane.sidebar.active {
			display: grid; position: fixed; left: var(--space-4); right: 4rem; top: 4.5rem; bottom: var(--space-4);
			z-index: 20; box-shadow: var(--shadow-2, 0 12px 28px rgba(0, 0, 0, .18));
		}
		.clientlist { max-height: 8.5rem; }
		.historylist { max-height: 8.5rem; }
		.composer { padding: var(--space-2) var(--space-3) var(--space-3); }
		.composer-row { flex-wrap: wrap; }
	}
</style>
