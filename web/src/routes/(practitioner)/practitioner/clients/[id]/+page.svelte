<script lang="ts">
	import { PUBLIC_API_BASE } from '$env/static/public';
	import { get, post, del } from '$lib/api';
	import { copyToClipboard } from '$lib/clipboard';
	import { toast } from '$lib/stores/toast';
	import Icon from '$lib/components/Icon.svelte';
	import Button from '$lib/components/Button.svelte';
	import Select from '$lib/components/Select.svelte';
	import TextField from '$lib/components/TextField.svelte';
	import Chip from '$lib/components/Chip.svelte';
	import Tabs from '$lib/components/Tabs.svelte';
	import { chunkedUpload } from '$lib/chunkedUpload';
	import { fileDrop } from '$lib/fileDrop';
	import { renderAnswerHtml } from '$lib/markdown';
	import { formatClientRecordMarkdown } from '$lib/recordFormat';

	let { data } = $props();
	// Split out of one long scroll into tabs (ux-implementation-spec.md#1) —
	// Overview (the Questionnaire Response) is what a practitioner should
	// see first on opening a client.
	// Found live, 2026-11-26: practitioners were confused navigating this
	// page — "Overview" (intake answers) and "Intake Links" (sending/
	// managing those links) read as two unrelated destinations despite
	// both being about the same thing ("this client's intake"), and it
	// wasn't obvious which tab to open for which task. Folded into one
	// "Overview" tab — everything intake-related lives together now, down
	// from 4 tabs to 3, each with a non-overlapping job: Overview (what do
	// I know about them, how do I get more), Record (their full clinical
	// picture), Sessions (my consult history with them).
	let active = $state('overview');

	function fileUrl(fileId: string) {
		return `${PUBLIC_API_BASE}/api/me/clients/${data.client.id}/files/${fileId}`;
	}

	// --- Journey redesign: the client page is the hub, not one of several
	// equal-weight destinations. One status, one primary next action —
	// instead of six flat tabs with no sense of "what do I do next" and
	// no way to even start a consult without leaving this page entirely
	// (found live: Consult and Clients were two disconnected lists; to
	// talk to a client you had to leave their page and re-find them in a
	// separate one). ------------------------------------------------------
	let links = $state<any[]>(data.links ?? []);
	const finalReport = $derived(
		(data.documents ?? []).find((d: any) => d.kind === 'client_report' && d.status === 'final')
	);
	const hasAnySession = $derived((data.sessions ?? []).length > 0);
	const hasQuestionnaireResponse = $derived(!!data.intake?.response);
	const openQuestionnaireLink = $derived(
		links.find((l: any) => l.kind === 'questionnaire' && l.status !== 'submitted')
	);
	const status = $derived.by(() => {
		if (finalReport) return {
			label: 'Client Report ready', detail: 'Finalized — download the PDF and send it to your client.',
			cta: 'Open report', href: `/practitioner/consult?client=${data.client.id}&session=${finalReport.session_id}&pane=doc&kind=client_report`
		};
		if (hasAnySession) return {
			label: 'Consult in progress', detail: 'No report finalized yet.',
			cta: 'Continue consult', href: `/practitioner/consult?client=${data.client.id}`
		};
		if (hasQuestionnaireResponse) return {
			label: 'Ready for consult', detail: 'Intake form received — nothing scheduled yet.',
			cta: 'Start consult', href: `/practitioner/consult?client=${data.client.id}`
		};
		if (openQuestionnaireLink) return {
			label: 'Awaiting response', detail: 'An intake link was sent and not yet submitted.',
			cta: null
		};
		return {
			label: 'No intake sent', detail: 'Send one to get started with this client.',
			cta: 'Send an intake form', action: () => { active = 'overview'; showSendPicker = true; }
		};
	});

	// "Send a questionnaire" directly from this page — used to mean
	// leaving the client entirely, going to the separate Questionnaires
	// page, and re-finding this same client in a dropdown there.
	let showSendPicker = $state(false);
	let selectedQuestionnaireId = $state('');
	let sendingQuestionnaire = $state(false);
	const followupQuestionnaires = $derived((data.questionnaires ?? []).filter((q: any) => q.kind === 'followup'));
	async function sendQuestionnaire() {
		if (!selectedQuestionnaireId) return;
		sendingQuestionnaire = true;
		try {
			const result = await post(fetch, `/me/questionnaires/${selectedQuestionnaireId}/links`, {
				client_id: data.client.id
			});
			links = [result, ...links];
			showSendPicker = false;
			toast('Intake link created — copy it from the list below.');
		} catch (err: any) {
			toast(err.message, 'alert');
		} finally {
			sendingQuestionnaire = false;
		}
	}
	function linkUrl(l: any) {
		return `${window.location.origin}/intake/${l.token}`;
	}
	async function copyLinkUrl(l: any) {
		if (await copyToClipboard(linkUrl(l))) toast('Link copied.');
		else toast('Could not copy automatically — please copy the link manually.', 'alert');
	}

	let uploadLinkUrl = $state('');
	let creatingUploadLink = $state(false);
	async function createUploadLink() {
		creatingUploadLink = true;
		try {
			const result = await post(fetch, `/me/clients/${data.client.id}/upload-links`, {});
			uploadLinkUrl = `${window.location.origin}${result.url}`;
		} catch (err: any) {
			toast(err.message, 'alert');
		} finally {
			creatingUploadLink = false;
		}
	}
	async function copyUploadLink() {
		if (await copyToClipboard(uploadLinkUrl)) toast('Link copied.');
		else toast('Could not copy automatically — please copy the link manually.', 'alert');
	}

	// Before this, the only way a file reached a client's record was the
	// client-facing upload link — no path for the practitioner to attach
	// something themselves (a prior clinic's labs, a scanned referral)
	// on day one, before any link is ever sent. Direct practitioner-side
	// upload, mirroring the intake page's own direct-vs-chunked split.
	// Lives in the Record tab now (not a separate Files list) — every
	// upload becomes a Record entry itself (app/main.py's
	// _save_uploaded_file), so that's where the result actually lands.
	const DIRECT_UPLOAD_LIMIT = 20 * 1024 * 1024;
	let uploadingFile = $state(false);
	let fileInput: HTMLInputElement | undefined = $state();
	let dragOver = $state(false);

	function onFilesPicked(e: Event) {
		const picked = (e.target as HTMLInputElement).files;
		if (picked?.length) handleFiles(Array.from(picked));
	}

	async function reloadRecord() {
		const [r, f] = await Promise.all([
			get(fetch, `/me/clients/${data.client.id}/record`).catch(() => null),
			get(fetch, `/me/clients/${data.client.id}/files`).catch(() => null)
		]);
		if (r) {
			entries = r.entries ?? [];
			clinicalState = r.clinical_state ?? [];
		}
		if (f) files = f;
	}

	async function handleFiles(picked: File[]) {
		uploadingFile = true;
		try {
			for (const file of picked) {
				if (file.size > DIRECT_UPLOAD_LIMIT) {
					await chunkedUpload(`/me/clients/${data.client.id}/files`, file);
				} else {
					const form = new FormData();
					form.set('file', file);
					const res = await fetch(`${PUBLIC_API_BASE}/api/me/clients/${data.client.id}/files`, {
						method: 'POST',
						credentials: 'include',
						body: form
					});
					if (!res.ok) throw new Error('Could not upload ' + file.name + '.');
				}
			}
			toast('File uploaded.');
			// Every upload now creates its own Record entry server-side —
			// reload Record so it shows up without a manual page refresh.
			// Its AI doc_type/summary/highlights classify in the background
			// (a few seconds, not instant) and show "Processing…" until the
			// next load picks them up.
			await reloadRecord();
		} catch (err: any) {
			toast(err.message || 'Could not upload the file.', 'alert');
		} finally {
			uploadingFile = false;
			if (fileInput) fileInput.value = '';
		}
	}

	// session_documents rows have no `filename` — this list used to fall
	// back to the raw `kind` string. The Consult Draft Editor makes these
	// rows real and user-facing, so the fallback is replaced outright
	// with a proper label, a draft/final pill, and a deep link back into
	// the document pane that produced it.
	const DOCUMENT_KIND_LABELS: Record<string, string> = {
		clinician_note: 'Practitioner Note',
		client_report: 'Client Report',
		care_plan: 'Care Plan'
	};

	// A session's own generated documents, shown inline under it in the
	// Sessions tab — the separate top-level "Documents" tab these used to
	// live under was just this same list with an extra click, not a
	// different piece of information.
	const documentsBySession = $derived.by(() => {
		const map: Record<string, any[]> = {};
		for (const d of data.documents ?? []) {
			(map[d.session_id] ??= []).push(d);
		}
		return map;
	});
	const sessionById = $derived.by(() => {
		const map: Record<string, any> = {};
		for (const s of data.sessions ?? []) map[s.id] = s;
		return map;
	});
	const allReports = $derived.by(() => {
		return [...(data.documents ?? [])].sort((a: any, b: any) =>
			(b.updated_at || b.created_at || '').localeCompare(a.updated_at || a.created_at || '')
		);
	});
	const finalizedReports = $derived(allReports.filter((d: any) => d.status === 'final'));

	// The consult pipeline's patient context (app/patient/context.py) has
	// always read conditions/medications/labs — nothing ever wrote them
	// until now (found live, 2026-09-14: every real client's recent_labs
	// was empty because there was no way to record one, not because none
	// existed). This panel is that missing write path.
	const KIND_LABELS: Record<string, string> = {
		protocol: 'Client Protocol (Phased)',
		lab: 'Lab / test result',
		condition: 'Condition',
		medication: 'Medication',
		note: 'Note',
		history: 'History',
		document: 'Document'
	};

	// Groups the unified Record timeline by what a practitioner actually
	// wants to scan together — "everything about this client's labs" in
	// one place, whether it came from a manual entry or an uploaded PDF —
	// rather than one flat chronological list of every kind mixed in.
	// "document" is upload-only (see vault.KINDS); "note"/"history" are the
	// older, pre-condition/medication kinds and group alongside it since
	// none of the three carry structured clinical meaning on their own.
	const KIND_TO_CATEGORY: Record<string, string> = {
		lab: 'lab', condition: 'condition', medication: 'medication', protocol: 'protocol',
		document: 'documents', note: 'documents', history: 'documents'
	};
	const CATEGORY_LABELS: Record<string, string> = {
		lab: 'Labs & Trends', condition: 'Conditions', medication: 'Medications',
		protocol: 'Protocols', documents: 'Documents & Notes'
	};
	const CATEGORY_ORDER = ['lab', 'condition', 'medication', 'protocol', 'documents'];

	// specs/v9 — what app/reasoning/document_insights.py classifies an
	// uploaded file as. Shown as a chip on any Record entry backed by a
	// file; a document with no ai_doc_type yet (background job pending or
	// failed) falls back to "Processing…" rather than a blank chip.
	const DOC_TYPE_LABELS: Record<string, string> = {
		lab_result: 'Lab result', imaging_report: 'Imaging report', clinical_note: 'Clinical note',
		prescription: 'Prescription', intake_form: 'Intake form', insurance: 'Insurance',
		referral: 'Referral', other: 'Document'
	};
	const SYSTEM_LABELS: Record<string, string> = {
		iron_cbc: 'Iron & Blood (CBC)',
		thyroid: 'Thyroid Panel',
		hormones: 'Hormones & DUTCH',
		gut: 'Gut & Microbiome',
		hpa: 'HPA & Adrenals',
		nutrients: 'Nutrients & Methylation',
		metabolic: 'Metabolic, Liver & Kidney',
		inflammation: 'Inflammation & Immune',
		other: 'Other Markers'
	};
	const SYSTEM_ORDER = ['iron_cbc', 'thyroid', 'hormones', 'gut', 'hpa', 'nutrients', 'metabolic', 'inflammation', 'other'];

	let markerHistory = $state<any[]>(data.record?.marker_history ?? []);
	let markerFilter = $state<'all' | 'flagged' | 'in_range'>('all');
	let markerQuery = $state('');
	let markerSystemFilter = $state<string>('all');

	const latestMarkers = $derived.by(() => {
		const byLabel = new Map<string, any>();
		for (const m of clinicalState) {
			const key = (m.label || m.display_label || '').toLowerCase().trim();
			const prev = byLabel.get(key);
			if (!prev || (m.valid_from || m.created_at || '') >= (prev.valid_from || prev.created_at || '')) {
				byLabel.set(key, m);
			}
		}
		return Array.from(byLabel.values());
	});
	const previousByLabel = $derived.by(() => {
		const map = new Map<string, any>();
		const grouped = new Map<string, any[]>();
		for (const m of markerHistory) {
			const key = (m.label || m.display_label || '').toLowerCase().trim();
			(grouped.get(key) ?? (() => { const arr: any[] = []; grouped.set(key, arr); return arr; })()).push(m);
		}
		for (const [key, list] of grouped.entries()) {
			const sorted = [...list].sort((a, b) => (b.valid_from || b.created_at || '').localeCompare(a.valid_from || a.created_at || ''));
			if (sorted.length > 1) map.set(key, sorted[1]);
		}
		return map;
	});
	const systemsSummary = $derived.by(() => {
		return SYSTEM_ORDER.map((sys) => {
			const items = latestMarkers.filter((m: any) => (m.system || 'other') === sys);
			const flagged = items.filter((m: any) => m.flag === 'high' || m.flag === 'low');
			return {
				key: sys,
				label: SYSTEM_LABELS[sys],
				total: items.length,
				flagged,
				items
			};
		}).filter((s) => s.total > 0);
	});
	const filteredBiomarkers = $derived.by(() => {
		const q = markerQuery.trim().toLowerCase();
		return latestMarkers.filter((m: any) => {
			if (markerFilter === 'flagged' && m.flag !== 'high' && m.flag !== 'low') return false;
			if (markerFilter === 'in_range' && m.flag !== 'in_range') return false;
			if (markerSystemFilter !== 'all' && (m.system || 'other') !== markerSystemFilter) return false;
			if (q) {
				const hay = `${m.display_label ?? ''} ${m.label ?? ''} ${m.reference_range ?? ''}`.toLowerCase();
				if (!hay.includes(q)) return false;
			}
			return true;
		});
	});
	const biomarkersGroupedBySystem = $derived.by(() => {
		const map: Record<string, any[]> = {};
		for (const m of filteredBiomarkers) {
			const sys = m.system || 'other';
			(map[sys] ??= []).push(m);
		}
		return map;
	});
	function openSystemBiomarkers(sys: string) {
		markerSystemFilter = sys;
		markerFilter = 'all';
		active = 'biomarkers';
	}

	function trendArrow(trend: string | null) {
		return trend === 'rising' ? '↑' : trend === 'falling' ? '↓' : trend === 'stable' ? '→' : '';
	}
	function markerTone(flag: string | null) {
		if (flag === 'high' || flag === 'low') return 'warn';
		if (flag === 'in_range') return 'ok';
		return 'neutral';
	}
	// Legacy marker only — clients could once self-add record entries via
	// POST /api/me/entries, but that route no longer exists (clients have
	// no account to call it from). This only ever matches pre-removal rows;
	// kept so those render correctly, not because the write path still exists.
	const PATIENT_REPORTED_PREFIX = '[patient-reported] ';
	function entryText(content: string) {
		return content.startsWith(PATIENT_REPORTED_PREFIX)
			? content.slice(PATIENT_REPORTED_PREFIX.length)
			: content;
	}
	function isClientReported(content: string) {
		return content.startsWith(PATIENT_REPORTED_PREFIX);
	}
	let entries = $state<any[]>(data.record?.entries ?? []);
	let clinicalState = $state<any[]>(data.record?.clinical_state ?? []);
	let files = $state<any[]>(data.files ?? []);
	let entryKind = $state('lab');
	let entryContent = $state('');
	let addingEntry = $state(false);
	let deletingEntry = $state<string | null>(null);
	let recordCategory = $state<string>('all');
	let showAddForm = $state(false);
	let showUploadZone = $state(false);
	let expandedEntries = $state<Record<string, boolean>>({});
	let recordQuery = $state('');

	const groupedEntries = $derived.by(() => {
		const q = recordQuery.trim().toLowerCase();
		const map: Record<string, any[]> = {};
		for (const e of entries) {
			if (q) {
				const hay = `${e.file?.original_name ?? ''} ${e.file?.ai_summary ?? ''} ${e.content ?? ''} ${(e.file?.ai_highlights ?? []).map((h: any) => h.text).join(' ')}`.toLowerCase();
				if (!hay.includes(q)) continue;
			}
			const cat = KIND_TO_CATEGORY[e.kind] ?? 'documents';
			(map[cat] ??= []).push(e);
		}
		return map;
	});
	const flaggedMarkers = $derived.by(() => {
		// Deduplicate by normalized marker label so newer results overwrite older ones
		const byLabel = new Map<string, any>();
		for (const m of clinicalState) {
			const key = (m.label || m.display_label || '').toLowerCase().trim();
			const prev = byLabel.get(key);
			if (!prev || (m.valid_from || m.created_at || '') >= (prev.valid_from || prev.created_at || '')) {
				byLabel.set(key, m);
			}
		}
		return Array.from(byLabel.values()).filter((m: any) => m.flag === 'high' || m.flag === 'low');
	});
	const allHighlights = $derived.by(() => {
		const list: Array<{ text: string; severity: string; source: string; entryId: string }> = [];
		for (const e of entries) {
			const src = e.file?.original_name ?? (KIND_LABELS[e.kind] ?? e.kind);
			for (const h of e.file?.ai_highlights ?? []) {
				if (h?.text) list.push({ text: h.text, severity: h.severity ?? 'info', source: src, entryId: e.id });
			}
		}
		return list.sort((a, b) => (a.severity === 'flag' ? -1 : 1) - (b.severity === 'flag' ? -1 : 1));
	});
	const flaggedHighlights = $derived(allHighlights.filter((h) => h.severity === 'flag'));
	const flaggedDisplayCount = $derived(flaggedMarkers.length || flaggedHighlights.length);
	const atmEntry = $derived(
		entries.find((e: any) => (e.content ?? '').includes('Functional Medicine ATM Matrix'))
	);
	function previewExcerpt(raw: string): string {
		const cleaned = raw
			.replace(/^([^\n:]+?\.(?:pdf|png|jpg|jpeg|txt|csv))\s*\(([^)]+)\):\s*/is, '')
			.replace(/\bSURNAME\b[\s\S]*?\bTELEPHONE\b\s*[+\d\s()-]{6,}/gi, '')
			.replace(/\b(?:Test\s+name|Parameter|Analyte|Test)\s+Result\s+Unit\s+(?:Normal\s+Range|Ref(?:erence)?\s*Range)\b/gi, '')
			.replace(/\s+/g, ' ')
			.trim();
		return cleaned.length > 220 ? cleaned.slice(0, 220).trimEnd() + '…' : cleaned;
	}
	const visibleCategories = $derived(
		recordCategory === 'all' ? CATEGORY_ORDER : CATEGORY_ORDER.filter((c) => c === recordCategory)
	);
	const intakeQuestions = $derived(
		(data.intake?.questionnaire?.questions ?? []).filter((q: any) => q.input_type !== 'info')
	);
	function toggleExpandEntry(id: string) {
		expandedEntries = { ...expandedEntries, [id]: !expandedEntries[id] };
	}
	function openRecordCategory(cat: string) {
		active = 'record';
		recordCategory = cat;
	}

	async function addEntry(e: Event) {
		e.preventDefault();
		if (!entryContent.trim()) return;
		addingEntry = true;
		try {
			const entry = await post(fetch, `/me/clients/${data.client.id}/entries`, {
				kind: entryKind, content: entryContent.trim()
			});
			entries = [entry, ...entries];
			entryContent = '';
			toast(`${KIND_LABELS[entryKind]} added to the record.`);
		} catch (err: any) {
			toast(err.message, 'alert');
		} finally {
			addingEntry = false;
		}
	}

	async function removeEntry(id: string) {
		deletingEntry = id;
		try {
			await del(fetch, `/me/clients/${data.client.id}/entries/${id}`);
			entries = entries.filter((e) => e.id !== id);
		} catch (err: any) {
			toast(err.message, 'alert');
		} finally {
			deletingEntry = null;
		}
	}

	// POST .../summary has existed since v1 (app/llm.py's summarize_session())
	// but had no UI anywhere to reach it — specs/v4/04-known-issues.md#h6.
	// specs/v4.1/03 CR3 — the toast claimed "saved to the client record" but
	// nothing re-read it on load, so a real, persisted summary looked gone
	// after a reload. Seed from data.sessions[*].summary (now returned by
	// GET .../sessions, backed by record_entries.session_id) instead of
	// only ever holding it in this component's own runtime state.
	// The intake GET route (app/main.py me_get_intake) was always fetched
	// here but never rendered — opening this page marked the questionnaire
	// "viewed" (app/vault.py mark_intake_viewed) without ever showing the
	// practitioner the answers that triggered that flag. This is that
	// missing render (journey-audit finding #1).
	function formatAnswer(q: any, value: any) {
		if (q.input_type === 'multi_choice') {
			return Array.isArray(value) && value.length ? value.join(', ') : '—';
		}
		return value === undefined || value === null || value === '' ? '—' : String(value);
	}

	let summarizing = $state<string | null>(null);
	let summaries = $state<Record<string, string>>(
		Object.fromEntries((data.sessions ?? []).filter((s: any) => s.summary).map((s: any) => [s.id, s.summary]))
	);

	async function summarize(sessionId: string) {
		summarizing = sessionId;
		try {
			const res = await post(fetch, `/me/clients/${data.client.id}/sessions/${sessionId}/summary`);
			summaries = { ...summaries, [sessionId]: res.summary };
			toast('Session summary saved to the client record.');
		} catch (err: any) {
			toast(err.message, 'alert');
		} finally {
			summarizing = null;
		}
	}
</script>

<svelte:head><title>{data.client.name} — Practitioner portal</title></svelte:head>

<div class="pane-row"><div class="detail-pane"><div class="detail-head"><div class="head-title"><span class="head-ico"><Icon name="user-card" size={16} /></span><h1>{data.client.name}</h1></div></div>
	<p><strong>{data.client.name}</strong> — {data.client.email}</p>
	<p class="hint">{data.client.country ?? 'Country not set'} · DOB {data.client.dob ?? 'not set'}</p>

	<div class="status-banner">
		<div class="status-text">
			<div class="status-label">{status.label}</div>
			<p class="hint status-detail">{status.detail}</p>
		</div>
		{#if status.cta && status.href}
			<Button href={status.href}>{status.cta}</Button>
		{:else if status.cta && status.action}
			<Button onclick={status.action}>{status.cta}</Button>
		{/if}
	</div>

	{#if flaggedMarkers.length || flaggedHighlights.length}
		<div class="top-flagged-bar">
			<div class="tfb-head">
				<span class="tfb-title">Flagged recent results</span>
				<div class="tfb-links">
					<button type="button" class="tfb-link" onclick={() => openRecordCategory('lab')}>View in Record</button>
					<a class="tfb-link" href="/practitioner/consult?client={data.client.id}">Consult →</a>
				</div>
			</div>
			<div class="tfb-chips">
				{#each flaggedMarkers as m (m.id)}
					<div class="tfb-pill tfb-pill-{m.flag}">
						<span class="tfb-name">{m.display_label}</span>
						<strong>{m.value ?? '—'} {m.unit ?? ''}</strong>
						{#if m.reference_range}<span class="tfb-ref">({m.reference_range})</span>{/if}
						<Chip tone={markerTone(m.flag)}>{m.flag}</Chip>
						{#if m.trend}<span class="trend trend-{m.trend}">{trendArrow(m.trend)}</span>{/if}
					</div>
				{/each}
				{#if !flaggedMarkers.length}
					{#each flaggedHighlights.slice(0, 3) as h}
						<div class="tfb-pill tfb-pill-high">
							<span class="tfb-name">{h.source}:</span>
							<span>{h.text}</span>
						</div>
					{/each}
				{/if}
			</div>
		</div>
	{/if}

	<div class="tabbar">
		<Tabs bind:active tabs={[
			{ id: 'overview', label: 'Clinical Snapshot' },
			{ id: 'biomarkers', label: `Biomarkers & Trends (${latestMarkers.length})` },
			{ id: 'record', label: `Documents & Notes (${entries.length})` },
			{ id: 'sessions', label: `Consults & Reports (${data.sessions?.length ?? 0})` }
		]} />
	</div>

	{#if active === 'overview'}
		<div class="summary-grid">
			<button type="button" class="summary-card" class:warn={flaggedDisplayCount > 0} onclick={() => { markerFilter = 'flagged'; markerSystemFilter = 'all'; active = 'biomarkers'; }}>
				<span class="sc-num">{flaggedDisplayCount}</span>
				<span class="sc-label">Flagged Markers</span>
			</button>
			<button type="button" class="summary-card" onclick={() => { markerFilter = 'all'; markerSystemFilter = 'all'; active = 'biomarkers'; }}>
				<span class="sc-num">{latestMarkers.length}</span>
				<span class="sc-label">Tracked Biomarkers</span>
			</button>
			<button type="button" class="summary-card" onclick={() => openRecordCategory('condition')}>
				<span class="sc-num">{groupedEntries.condition?.length ?? 0}</span>
				<span class="sc-label">Conditions</span>
			</button>
			<button type="button" class="summary-card" onclick={() => openRecordCategory('medication')}>
				<span class="sc-num">{groupedEntries.medication?.length ?? 0}</span>
				<span class="sc-label">Meds &amp; Supps</span>
			</button>
			<button type="button" class="summary-card" onclick={() => openRecordCategory('all')}>
				<span class="sc-num">{files.length}</span>
				<span class="sc-label">Documents</span>
			</button>
			<button type="button" class="summary-card" onclick={() => (active = 'sessions')}>
				<span class="sc-num">{data.sessions?.length ?? 0}</span>
				<span class="sc-label">Consults</span>
			</button>
		</div>

		<div class="snapshot-grid">
			<div class="snapshot-col">
				<div class="rail-section card-section">
					<div class="section-head">
						<h2>Functional Systems Matrix</h2>
						<button type="button" class="tfb-link" onclick={() => { markerFilter = 'all'; markerSystemFilter = 'all'; active = 'biomarkers'; }}>All markers →</button>
					</div>
					{#if !systemsSummary.length}
						<p class="hint">No structured biomarkers extracted yet — upload a lab PDF or add a lab entry to populate system-level tracking.</p>
					{:else}
						<div class="systems-grid">
							{#each systemsSummary as sys (sys.key)}
								<button type="button" class="sys-card" class:sys-warn={sys.flagged.length > 0} onclick={() => openSystemBiomarkers(sys.key)}>
									<div class="sys-top">
										<span class="sys-name">{sys.label}</span>
										{#if sys.flagged.length}
											<Chip tone="warn">{sys.flagged.length} flagged</Chip>
										{:else}
											<Chip tone="ok">Optimal / In range</Chip>
										{/if}
									</div>
									<div class="sys-markers">
										{#each (sys.flagged.length ? sys.flagged : sys.items).slice(0, 3) as m (m.id)}
											<span class="sys-m-row">
												<span>{m.display_label}</span>
												<strong>{m.value ?? '—'} {m.unit ?? ''}</strong>
											</span>
										{/each}
									</div>
									<span class="sys-foot">{sys.total} tracked · View panel →</span>
								</button>
							{/each}
						</div>
					{/if}
				</div>

				{#if atmEntry}
					<div class="rail-section card-section">
						<div class="section-head">
							<h2>ATM Matrix (Antecedents · Triggers · Mediators)</h2>
						</div>
						<div class="record-md answer">
							{@html renderAnswerHtml(formatClientRecordMarkdown(atmEntry.content))}
						</div>
					</div>
				{/if}

				{#if groupedEntries.condition?.length || groupedEntries.medication?.length}
					<div class="rail-section card-section">
						<div class="section-head">
							<h2>Active Conditions, Meds &amp; Supplements</h2>
							<button type="button" class="tfb-link" onclick={() => openRecordCategory('condition')}>Edit in Record →</button>
						</div>
						<div class="care-pills">
							{#each groupedEntries.condition ?? [] as c (c.id)}
								<span class="care-pill care-cond">Condition: {entryText(c.content)}</span>
							{/each}
							{#each groupedEntries.medication ?? [] as m (m.id)}
								<span class="care-pill care-med">Rx/Supp: {m.file?.original_name ?? entryText(m.content)}</span>
							{/each}
						</div>
					</div>
				{/if}
			</div>

			<div class="snapshot-col">
				<div class="rail-section card-section">
					<div class="section-head">
						<h2>Reports ({finalizedReports.length} finalized · {allReports.length} total)</h2>
						<button type="button" class="tfb-link" onclick={() => (active = 'sessions')}>All reports →</button>
					</div>
					{#if !allReports.length}
						<p class="hint">No reports drafted yet — generate a Client Report or Care Plan inside Consult.</p>
					{:else}
						<ul class="compact-list">
							{#each (finalizedReports.length ? finalizedReports : allReports).slice(0, 5) as d (d.id)}
								{@const sess = sessionById[d.session_id]}
								<li class="compact-row">
									<div class="row-meta">
										<a href="/practitioner/consult?client={data.client.id}&session={d.session_id}&pane=doc&kind={d.kind}" class="entry-file-link">
											{DOCUMENT_KIND_LABELS[d.kind] ?? d.kind}
										</a>
										<span class="pill" class:final={d.status === 'final'}>{d.status === 'final' ? 'Final' : 'Draft'}</span>
										{#if sess?.title || sess?.last_question}<span class="hint">{(sess.title ?? sess.last_question).slice(0, 40)}</span>{/if}
									</div>
									<div class="row-meta">
										<span class="hint">{(d.updated_at || d.created_at || '').slice(0, 10)}</span>
										{#if d.kind === 'client_report' && d.status === 'final'}
											<a class="pdf-link"
												href="{PUBLIC_API_BASE}/api/me/clients/{data.client.id}/sessions/{d.session_id}/documents/{d.kind}/pdf"
												target="_blank" rel="noopener">PDF</a>
										{/if}
									</div>
								</li>
							{/each}
						</ul>
					{/if}
				</div>

		<div class="rail-section card-section">
			<div class="section-head">
				<h2>Uploaded Documents ({files.length})</h2>
				<Button variant="outlined" onclick={() => { active = 'record'; showUploadZone = true; }}>Upload file</Button>
			</div>
			{#if !files.length}
				<p class="hint">No documents uploaded yet — upload files in the Record tab or directly in Consult.</p>
			{:else}
				<ul class="compact-list">
					{#each files as f (f.id)}
						<li class="compact-row">
							<a href={fileUrl(f.id)} target="_blank" rel="noopener" class="entry-file-link">{f.original_name}</a>
							<div class="row-meta">
								{#if f.ai_doc_type}
									<Chip tone="accent">{DOC_TYPE_LABELS[f.ai_doc_type] ?? f.ai_doc_type}</Chip>
								{:else if f.category === 'lab'}
									<Chip tone="accent">Lab report</Chip>
								{:else if f.extraction_status === 'failed'}
									<Chip tone="neutral">Unreadable</Chip>
								{/if}
								<span class="hint">{f.uploaded_at?.slice(0, 10) ?? ''}</span>
							</div>
						</li>
					{/each}
				</ul>
			{/if}
		</div>

		<div class="rail-section card-section">
			<div class="section-head">
				<h2>Intake Links ({links.length})</h2>
				<div class="link-actions">
					<Button variant="outlined" onclick={() => (showSendPicker = !showSendPicker)}>Send an intake form</Button>
					<Button variant="outlined" onclick={createUploadLink} loading={creatingUploadLink}>Get upload link</Button>
				</div>
			</div>
			{#if showSendPicker}
				<div class="send-picker">
					{#if !followupQuestionnaires.length}
						<p class="hint">No follow-up intake forms yet — create one on the <a href="/practitioner/questionnaires">Intake</a> page first.</p>
					{:else}
						<Select label="Intake form" bind:value={selectedQuestionnaireId}
							options={followupQuestionnaires.map((q: any) => ({ value: q.id, label: q.title }))} />
						<Button onclick={sendQuestionnaire} loading={sendingQuestionnaire} disabled={!selectedQuestionnaireId}>Create link</Button>
					{/if}
				</div>
			{/if}
			{#if uploadLinkUrl}
				<p class="hint link-text">{uploadLinkUrl} <button type="button" class="copy-btn" onclick={copyUploadLink}>Copy</button></p>
			{/if}
			{#if !links.length}
				<p class="hint">No links sent yet.</p>
			{:else}
				<ul class="compact-list">
					{#each links as l (l.token)}
						<li class="compact-row">
							<div class="row-meta">
								<strong>{l.kind === 'upload' ? 'Upload link' : 'Intake link'}</strong>
								<span class="pill" class:final={l.status === 'submitted'}>{l.status === 'submitted' ? 'Submitted' : 'Open'}</span>
								<span class="hint">{l.created_at?.slice(0, 10) ?? ''}</span>
							</div>
							{#if l.status !== 'submitted'}
								<button type="button" class="copy-btn" onclick={() => copyLinkUrl(l)}>Copy link</button>
							{/if}
						</li>
					{/each}
				</ul>
			{/if}
		</div>

		{#if data.intake?.response}
			<details class="rail-section intake-panel" open={intakeQuestions.length <= 6}>
				<summary class="intake-summary">
					<span>Intake Response ({intakeQuestions.length} items)</span>
					<span class="hint">Submitted {data.intake.response.submitted_at?.slice(0, 10) ?? ''}</span>
				</summary>
				<ul class="list intake-answers">
					{#each intakeQuestions as q (q.id)}
						<li class="intake-answer">
							<div class="iq-prompt">{q.prompt}</div>
							{#if q.input_type === 'repeater'}
								{#if (data.intake.response.answers[q.id] ?? []).length}
									<table class="iq-repeater">
										<thead><tr>{#each q.columns as col}<th>{col}</th>{/each}</tr></thead>
										<tbody>
											{#each data.intake.response.answers[q.id] as row}
												<tr>{#each q.columns as col}<td>{row[col] ?? '—'}</td>{/each}</tr>
											{/each}
										</tbody>
									</table>
								{:else}
									<div class="iq-value">—</div>
								{/if}
							{:else}
								<div class="iq-value">{formatAnswer(q, data.intake.response.answers[q.id])}</div>
							{/if}
						</li>
					{/each}
				</ul>
				{#if Object.keys(data.intake.notes ?? {}).length}
					<h3 class="iq-notes-h">Notes</h3>
					<ul class="list">
						{#each Object.entries(data.intake.notes) as [theme, note]}
							<li><strong>{theme}:</strong> {note}</li>
						{/each}
					</ul>
				{/if}
			</details>
		{:else}
			<p class="hint">No intake response yet — send a link above to get started.</p>
		{/if}
			</div>
		</div>

	{:else if active === 'biomarkers'}
		<div class="record-toolbar">
			<div class="filter-pills">
				<button type="button" class:on={markerFilter === 'all'} onclick={() => (markerFilter = 'all')}>
					All ({latestMarkers.length})
				</button>
				<button type="button" class:on={markerFilter === 'flagged'} onclick={() => (markerFilter = 'flagged')}>
					Flagged ({flaggedDisplayCount})
				</button>
				<button type="button" class:on={markerFilter === 'in_range'} onclick={() => (markerFilter = 'in_range')}>
					In Range
				</button>
				{#if markerSystemFilter !== 'all'}
					<button type="button" class="on" onclick={() => (markerSystemFilter = 'all')}>
						{SYSTEM_LABELS[markerSystemFilter] ?? markerSystemFilter} ×
					</button>
				{/if}
			</div>
			<div class="record-actions">
				<input type="search" class="record-search" bind:value={markerQuery} placeholder="Search biomarker…" aria-label="Search biomarkers" />
				<a class="consult-cta" href="/practitioner/consult?client={data.client.id}">Analyze in Consult →</a>
			</div>
		</div>

		{#if !latestMarkers.length}
			{#if flaggedHighlights.length}
				<div class="rail-section card-section">
					<div class="section-head">
						<h2>Flagged Lab Findings from Uploaded Reports ({flaggedHighlights.length})</h2>
						<a class="attention-action" href="/practitioner/consult?client={data.client.id}">Analyze in Consult →</a>
					</div>
					<ul class="attention-highlights">
						{#each flaggedHighlights as h}
							<li class="ah-item ah-flag">
								<span class="ah-badge">Flagged</span>
								<span class="ah-src">{h.source}</span>
								<span class="ah-text">{h.text}</span>
							</li>
						{/each}
					</ul>
				</div>
			{:else}
				<div class="rail-section card-section">
					<p class="hint">No biomarkers extracted yet. Upload a lab PDF in Documents &amp; Notes or add a lab entry to track longitudinal trends.</p>
				</div>
			{/if}
		{:else if !filteredBiomarkers.length}
			<div class="rail-section card-section">
				<p class="hint">No biomarkers match the current filter.</p>
			</div>
		{:else}
			<div class="bio-systems">
				{#each SYSTEM_ORDER as sys}
					{#if biomarkersGroupedBySystem[sys]?.length}
						<div class="rail-section card-section">
							<div class="section-head">
								<h2>{SYSTEM_LABELS[sys]} ({biomarkersGroupedBySystem[sys].length})</h2>
							</div>
							<div class="bio-table-wrap">
								<table class="bio-table">
									<thead>
										<tr>
											<th>Marker</th>
											<th>Latest Value</th>
											<th>Previous &amp; Trend</th>
											<th>Functional / Ref Range</th>
											<th>Status</th>
											<th>Updated</th>
										</tr>
									</thead>
									<tbody>
										{#each biomarkersGroupedBySystem[sys] as m (m.id)}
											{@const key = (m.label || m.display_label || '').toLowerCase().trim()}
											{@const prev = previousByLabel.get(key)}
											<tr>
												<td class="bio-name">{m.display_label}</td>
												<td class="bio-val"><strong>{m.value ?? '—'}</strong> {m.unit ?? ''}</td>
												<td class="bio-prev">
													{#if prev}
														<span>{prev.value ?? '—'} {prev.unit ?? ''}</span>
													{:else}
														<span class="hint">—</span>
													{/if}
													{#if m.trend}
														<span class="trend trend-{m.trend}">{trendArrow(m.trend)} {m.trend}</span>
													{/if}
												</td>
												<td class="bio-ref">{m.reference_range || '—'}</td>
												<td><Chip tone={markerTone(m.flag)}>{m.flag ?? 'unknown'}</Chip></td>
												<td class="hint">{(m.valid_from || m.created_at || '').slice(0, 10)}</td>
											</tr>
										{/each}
									</tbody>
								</table>
							</div>
						</div>
					{/if}
				{/each}
			</div>
		{/if}

	{:else if active === 'record'}
		<div class="record-toolbar">
			<div class="filter-pills">
				<button type="button" class:on={recordCategory === 'all'} onclick={() => (recordCategory = 'all')}>
					All ({entries.length})
				</button>
				{#each CATEGORY_ORDER as cat}
					{#if groupedEntries[cat]?.length}
						<button type="button" class:on={recordCategory === cat} onclick={() => (recordCategory = cat)}>
							{CATEGORY_LABELS[cat]} ({groupedEntries[cat].length})
						</button>
					{/if}
				{/each}
			</div>
			<div class="record-actions">
				<input type="search" class="record-search" bind:value={recordQuery} placeholder="Filter markers, files, notes…" aria-label="Filter record entries" />
				<Button variant="outlined" onclick={() => (showAddForm = !showAddForm)}>{showAddForm ? 'Hide form' : '+ Add entry'}</Button>
				<Button variant="outlined" onclick={() => (showUploadZone = !showUploadZone)}>{showUploadZone ? 'Hide upload' : 'Upload file'}</Button>
				<a class="consult-cta" href="/practitioner/consult?client={data.client.id}">Consult with AI →</a>
			</div>
		</div>

		{#if showAddForm}
			<div class="rail-section card-section">
				<form class="entry-form" onsubmit={addEntry}>
					<Select label="Kind" bind:value={entryKind} disabled={addingEntry}
						options={Object.entries(KIND_LABELS).filter(([v]) => v !== 'document').map(([value, label]) => ({ value, label }))} />
					<TextField label="Details" type="textarea" bind:value={entryContent} required disabled={addingEntry}
						placeholder="e.g. Fasting glucose 92 mg/dL, 2026-09-14" />
					<Button type="submit" loading={addingEntry}>Add to record</Button>
				</form>
			</div>
		{/if}

		{#if showUploadZone}
			<div class="rail-section">
				<label class="dropzone" class:drag-over={dragOver} use:fileDrop={handleFiles}
					ondragenter={() => (dragOver = true)} ondragleave={() => (dragOver = false)} ondrop={() => (dragOver = false)}>
					<Icon name="upload" size={18} />
					<span>{uploadingFile ? 'Uploading…' : 'Drag files here, or click to choose'}</span>
					<span class="hint">Labs, imaging, referrals, anything for this client — AI reads it, sorts it in below.</span>
					<input bind:this={fileInput} type="file" multiple onchange={onFilesPicked} disabled={uploadingFile} hidden />
				</label>
			</div>
		{/if}

		{@const hasAttention = Boolean((flaggedMarkers.length || allHighlights.length) && !recordQuery.trim())}
		<div class="record-columns" class:two-col={hasAttention}>
			{#if hasAttention}
				<aside class="attention-panel">
					<div class="attention-head">
						<div>
							<span class="attention-eyebrow">Clinical Attention</span>
							<h2>Flagged markers &amp; key findings</h2>
						</div>
						<a class="attention-action" href="/practitioner/consult?client={data.client.id}">Review in Consult →</a>
					</div>
					{#if flaggedMarkers.length}
						<div class="marker-grid">
							{#each flaggedMarkers as m (m.id)}
								<div class="marker-card marker-card-{m.flag}">
									<div class="mc-top">
										<span class="mc-name">{m.display_label}</span>
										<Chip tone={markerTone(m.flag)}>{m.flag}</Chip>
									</div>
									<div class="mc-val">{m.value ?? '—'} <span class="mc-unit">{m.unit ?? ''}</span></div>
									<div class="mc-meta">
										{#if m.reference_range}<span>Ref: {m.reference_range}</span>{/if}
										{#if m.trend}<span class="trend trend-{m.trend}">{trendArrow(m.trend)} {m.trend}</span>{/if}
									</div>
								</div>
							{/each}
						</div>
					{/if}
					{#if allHighlights.length}
						<ul class="attention-highlights">
							{#each allHighlights.slice(0, 6) as h}
								<li class="ah-item ah-{h.severity}">
									<span class="ah-badge">{h.severity === 'flag' ? 'Action' : 'Note'}</span>
									<span class="ah-text">{h.text}</span>
									<span class="ah-src">{h.source}</span>
								</li>
							{/each}
						</ul>
					{/if}
				</aside>
			{/if}

			<div class="record-main">
				{#if !entries.length}
					<p class="hint">Nothing recorded yet — conditions, medications, labs, and documents added here shape what the consult pipeline considers when answering.</p>
				{:else}
					{#each visibleCategories as cat}
						{#if groupedEntries[cat]?.length}
							<div class="rail-section category-section">
								<h2>{CATEGORY_LABELS[cat]} ({groupedEntries[cat].length})</h2>
								<ul class="list entries">
									{#each groupedEntries[cat] as e (e.id)}
										{@const rawBody = e.file?.ai_summary || entryText(e.content)}
										{@const isLong = rawBody.length > 220}
										{@const expanded = !!expandedEntries[e.id]}
										<li class="entry">
											<div class="er">
												<div class="er-main">
													{#if e.file}
														<a href={fileUrl(e.file.id)} target="_blank" rel="noopener" class="entry-file-link">{e.file.original_name}</a>
														{#if e.file.ai_doc_type}
															<Chip tone="accent">{DOC_TYPE_LABELS[e.file.ai_doc_type] ?? e.file.ai_doc_type}</Chip>
														{:else}
															<Chip tone="neutral">Processing…</Chip>
														{/if}
													{:else}
														<Chip tone="neutral">{KIND_LABELS[e.kind] ?? e.kind}</Chip>
													{/if}
													{#if isClientReported(e.content)}<Chip tone="accent">Client-reported</Chip>{/if}
													<span class="hint">{e.created_at?.slice(0, 10)}</span>
												</div>
												<div class="er-actions">
													<a class="entry-consult-link" href="/practitioner/consult?client={data.client.id}">Ask AI →</a>
													<button type="button" class="remove" onclick={() => removeEntry(e.id)} disabled={deletingEntry === e.id} title="Remove">×</button>
												</div>
											</div>
											{#if e.file?.ai_highlights?.length}
												<ul class="highlights">
													{#each e.file.ai_highlights as h}
														<li class="highlight highlight-{h.severity}">
															<span class="hl-tag">{h.severity === 'flag' ? 'Flagged' : 'Takeaway'}</span>
															<span>{h.text}</span>
														</li>
													{/each}
												</ul>
											{/if}
											{#if isLong && !expanded}
												<p class="entry-excerpt">{previewExcerpt(rawBody)}</p>
											{:else}
												<div class="record-md answer">
													{@html renderAnswerHtml(formatClientRecordMarkdown(rawBody))}
												</div>
											{/if}
											{#if isLong}
												<button type="button" class="show-more-btn" onclick={() => toggleExpandEntry(e.id)}>
													{expanded ? 'Collapse details' : 'View full details & lab values'}
												</button>
											{/if}
										</li>
									{/each}
								</ul>
							</div>
						{/if}
					{/each}
				{/if}
			</div>
		</div>
	{:else}
		<div class="rail-section card-section">
			<div class="section-head">
				<h2>Finalized &amp; Draft Reports ({finalizedReports.length} finalized · {allReports.length} total)</h2>
			</div>
			{#if !allReports.length}
				<p class="hint">No reports generated yet — open a consultation to draft and finalize a Client Report.</p>
			{:else}
				<ul class="compact-list">
					{#each allReports as d (d.id)}
						{@const sess = sessionById[d.session_id]}
						<li class="compact-row">
							<div class="row-meta">
								<a href="/practitioner/consult?client={data.client.id}&session={d.session_id}&pane=doc&kind={d.kind}" class="entry-file-link">
									{DOCUMENT_KIND_LABELS[d.kind] ?? d.kind}
								</a>
								<span class="pill" class:final={d.status === 'final'}>{d.status === 'final' ? 'Final' : 'Draft'}</span>
								{#if sess?.title || sess?.last_question}
									<span class="hint">{sess.title ?? sess.last_question}</span>
								{/if}
							</div>
							<div class="row-meta">
								<span class="hint">{(d.updated_at || d.created_at || '').slice(0, 10)}</span>
								{#if d.kind === 'client_report' && d.status === 'final'}
									<a class="pdf-link"
										href="{PUBLIC_API_BASE}/api/me/clients/{data.client.id}/sessions/{d.session_id}/documents/{d.kind}/pdf"
										target="_blank" rel="noopener">Download PDF</a>
								{/if}
							</div>
						</li>
					{/each}
				</ul>
			{/if}
		</div>

		<div class="rail-section"><h2>Sessions</h2>
			{#if !data.sessions?.length}
				<p class="hint">No consultation sessions yet.</p>
			{:else}
				<ul class="list">
					{#each data.sessions as s (s.id)}
						<li class="session">
							<div class="sr">
								<a href="/practitioner/consult?client={data.client.id}&session={s.id}">{s.title ?? s.last_question ?? s.id}</a>
								<Button variant="outlined" onclick={() => summarize(s.id)} loading={summarizing === s.id}>Summarize</Button>
							</div>
							{#if summaries[s.id]}<p class="summary">{summaries[s.id]}</p>{/if}
							{#if documentsBySession[s.id]?.length}
								<ul class="list doc-list session-docs">
									{#each documentsBySession[s.id] as d (d.id)}
										<li>
											<a href="/practitioner/consult?client={data.client.id}&session={d.session_id}&pane=doc&kind={d.kind}">
												{DOCUMENT_KIND_LABELS[d.kind] ?? d.kind}
											</a>
											<span class="pill" class:final={d.status === 'final'}>{d.status === 'final' ? 'Final' : 'Draft'}</span>
											{#if d.kind === 'client_report' && d.status === 'final'}
												<a class="pdf-link"
													href="{PUBLIC_API_BASE}/api/me/clients/{data.client.id}/sessions/{d.session_id}/documents/{d.kind}/pdf"
													target="_blank" rel="noopener">
													Download PDF
												</a>
											{/if}
										</li>
									{/each}
								</ul>
							{/if}
						</li>
					{/each}
				</ul>
			{/if}
		</div>
	{/if}
</div></div>

<style>
	.status-banner {
		display: flex; align-items: center; justify-content: space-between; gap: var(--space-4);
		margin-top: var(--space-4); padding: var(--space-4); border: 1px solid var(--line);
		border-radius: var(--r-lg); background: var(--accent-soft);
	}
	.status-label { font-weight: 700; color: var(--accent-ink); font-size: var(--text-base); }
	.status-detail { margin: .2rem 0 0; }
	.tabbar { margin: var(--space-4) 0; }
	.link-actions { display: flex; gap: var(--space-3); flex-wrap: wrap; margin-bottom: var(--space-3); }
	.send-picker {
		display: flex; align-items: flex-end; gap: var(--space-3); flex-wrap: wrap;
		padding: var(--space-3); border: 1px solid var(--line); border-radius: var(--r); background: var(--panel-2);
		margin-bottom: var(--space-3);
	}
	.send-picker :global(.field) { flex: 1 1 14rem; }
	.rail-section { margin-bottom: var(--space-5); }
	.intake-panel { padding: var(--space-4); border: 1px solid var(--line); border-radius: var(--r-lg); background: var(--panel-2); margin-bottom: var(--space-5); }
	.intake-answers { margin-top: var(--space-3); }
	.intake-answer { padding: var(--space-2) 0; border-bottom: 1px solid var(--line); }
	.intake-answer:last-child { border-bottom: none; }
	.iq-prompt { font-weight: 650; font-size: var(--text-sm); }
	.iq-value { font-size: var(--text-sm); color: var(--ink-2); white-space: pre-wrap; }
	.iq-notes-h { font-size: var(--text-sm); font-weight: 650; letter-spacing: .04em; color: var(--muted); margin: var(--space-4) 0 var(--space-2); }
	.iq-repeater { width: 100%; border-collapse: collapse; margin-top: .3rem; font-size: var(--text-sm); }
	.iq-repeater th, .iq-repeater td { text-align: left; padding: .3rem .5rem; border-bottom: 1px solid var(--line); }
	.rail-section h2 { font-size: var(--text-sm); font-weight: 650; letter-spacing: .04em; color: var(--muted); margin-bottom: var(--space-2); }
	.list { list-style: none; margin: 0; padding: 0; display: grid; gap: .5rem; }
	.doc-list li { display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; }
	.doc-list a { font-weight: 600; }
	.doc-list .pill {
		display: inline-flex; padding: 1px 7px; border-radius: 99px; font-size: 10px; font-weight: 700;
		text-transform: uppercase; letter-spacing: .03em; background: var(--warn-soft); color: var(--warn);
	}
	.doc-list .pill.final { background: var(--accent-soft); color: var(--accent-ink); }
	.pdf-link { font-size: var(--text-xs); font-weight: 650; color: var(--accent-ink); text-decoration: none; }
	.pdf-link:hover { text-decoration: underline; }
	.link-text { word-break: break-all; display: flex; align-items: center; gap: .5rem; margin-top: var(--space-2); }
	.copy-btn { border: none; background: var(--panel-2); border-radius: var(--r); padding: .2rem .6rem; font-size: var(--text-xs); font-weight: 650; cursor: pointer; flex: none; }
	.dropzone {
		display: flex; flex-direction: column; align-items: center; gap: .3rem; text-align: center;
		border: 1px dashed var(--line-2); background: var(--panel-2); border-radius: var(--r-lg);
		padding: var(--space-5) var(--space-4); font-size: var(--text-sm); font-weight: 650; cursor: pointer;
		color: var(--ink-2); margin-bottom: var(--space-3); transition: border-color .15s, background .15s;
	}
	.dropzone:hover, .dropzone.drag-over { border-color: var(--accent); background: var(--accent-soft); color: var(--accent-ink); }
	.dropzone .hint { font-weight: 400; max-width: 26rem; }
	.session { display: grid; gap: .35rem; }
	.session-docs { margin: .2rem 0 0 1rem; }
	.sr { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); }
	.record-md { font-size: var(--text-sm); line-height: 1.55; color: var(--ink); min-width: 0; }
	.record-md :global(h4) { font-size: .85rem; font-weight: 700; color: var(--ink); margin: .55rem 0 .25rem; }
	.record-md :global(p) { margin: .35rem 0; }
	.record-md :global(ul), .record-md :global(ol) { margin: .3rem 0; padding-left: 1.25rem; }
	.record-md :global(table) {
		display: block; overflow-x: auto; max-width: 100%; border-collapse: collapse;
		margin: .5rem 0; font-size: var(--text-xs);
	}
	.record-md :global(th), .record-md :global(td) {
		border: 1px solid var(--line); padding: .35rem .55rem; text-align: left; vertical-align: top;
	}
	.record-md :global(th) { background: var(--panel-2); font-weight: 650; }
	.summary { margin: 0; padding: var(--space-3); background: var(--panel-2); border-radius: var(--r); font-size: var(--text-sm); white-space: pre-wrap; }
	.entry-form { display: grid; gap: var(--space-3); }
	.entries { margin-top: var(--space-4); }
	.entry {
		padding: var(--space-4); border: 1px solid var(--line); border-radius: var(--r-lg);
		background: var(--panel); display: grid; gap: .55rem;
	}
	.er { display: flex; align-items: center; justify-content: space-between; gap: .6rem; flex-wrap: wrap; }
	.er-main { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; min-width: 0; }
	.er-actions { display: flex; align-items: center; gap: .5rem; flex-shrink: 0; }
	.entry-consult-link {
		font-size: var(--text-xs); font-weight: 650; color: var(--accent-ink);
		text-decoration: none; padding: .2rem .55rem; border-radius: 999px;
		background: var(--accent-soft);
	}
	.entry-consult-link:hover { text-decoration: underline; }
	.entry-excerpt { margin: 0; font-size: var(--text-sm); color: var(--ink-2); line-height: 1.5; }
	.remove {
		border: none; background: none; color: var(--muted); cursor: pointer;
		font-size: 1.1rem; line-height: 1; padding: .1rem .3rem; border-radius: var(--r);
	}
	.remove:hover:not(:disabled) { background: var(--danger-soft); color: var(--danger); }
	.remove:disabled { opacity: .5; cursor: not-allowed; }
	.content { margin: 0; font-size: var(--text-sm); white-space: pre-wrap; }

	.category-section { padding-top: var(--space-3); border-top: 1px solid var(--line); }
	.entry-file-link { font-weight: 650; }
	.ai-summary { margin: 0; font-size: var(--text-sm); color: var(--ink-2); }
	.highlights { list-style: none; margin: .15rem 0; padding: 0; display: grid; gap: .35rem; }
	.highlight {
		display: flex; align-items: baseline; gap: .5rem;
		font-size: var(--text-xs); line-height: 1.45; padding: .45rem .7rem; border-radius: var(--r);
		border-left: 3px solid var(--line); background: var(--panel-2); color: var(--ink);
	}
	.highlight-flag {
		border-left-color: var(--danger); background: color-mix(in srgb, var(--danger-soft) 70%, var(--panel));
	}
	.highlight-info { border-left-color: var(--accent); }
	.hl-tag {
		font-size: .68rem; font-weight: 700; text-transform: uppercase; letter-spacing: .04em;
		color: var(--muted); flex-shrink: 0;
	}
	.highlight-flag .hl-tag { color: var(--danger); }

	.record-search {
		border: 1px solid var(--line); border-radius: 999px; background: var(--panel);
		color: var(--ink); padding: .35rem .8rem; font: inherit; font-size: var(--text-xs); min-width: 210px;
	}
	.consult-cta {
		display: inline-flex; align-items: center; gap: .3rem;
		background: var(--accent); color: #fff; text-decoration: none;
		border-radius: 999px; padding: .4rem .9rem; font-size: var(--text-xs); font-weight: 650;
		white-space: nowrap;
	}
	.consult-cta:hover { opacity: .92; }

	.top-flagged-bar {
		padding: .75rem 1rem; margin-bottom: var(--space-3);
		border: 1px solid color-mix(in srgb, var(--danger) 30%, var(--line));
		border-radius: var(--r-lg); background: color-mix(in srgb, var(--danger-soft) 35%, var(--panel));
		display: grid; gap: .5rem;
	}
	.tfb-head { display: flex; align-items: center; justify-content: space-between; gap: .5rem; flex-wrap: wrap; }
	.tfb-title { font-size: var(--text-xs); font-weight: 750; text-transform: uppercase; letter-spacing: .05em; color: var(--danger); }
	.tfb-links { display: flex; align-items: center; gap: .75rem; }
	.tfb-link {
		background: none; border: none; padding: 0; font: inherit; font-size: var(--text-xs);
		font-weight: 650; color: var(--accent-ink); text-decoration: none; cursor: pointer;
	}
	.tfb-link:hover { text-decoration: underline; }
	.tfb-chips { display: flex; flex-wrap: wrap; gap: .45rem; }
	.tfb-pill {
		display: inline-flex; align-items: center; gap: .4rem; flex-wrap: wrap;
		padding: .3rem .65rem; border-radius: var(--r); background: var(--panel);
		border: 1px solid var(--line); font-size: var(--text-xs); color: var(--ink);
	}
	.tfb-name { font-weight: 700; }
	.tfb-ref { color: var(--muted); }

	.snapshot-grid { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, .85fr); gap: var(--space-4); align-items: start; }
	.snapshot-col { display: grid; gap: var(--space-4); min-width: 0; }
	@media (max-width: 960px) {
		.snapshot-grid { grid-template-columns: 1fr; }
	}
	.systems-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: .65rem; }
	.sys-card {
		display: grid; gap: .45rem; text-align: left; padding: .75rem .85rem;
		border: 1px solid var(--line); border-radius: var(--r); background: var(--panel-2);
		cursor: pointer; color: inherit; transition: border-color .12s, background .12s;
	}
	.sys-card:hover { border-color: var(--accent-ink); background: var(--panel); }
	.sys-card.sys-warn { border-color: color-mix(in srgb, var(--warn) 45%, var(--line)); }
	.sys-top { display: flex; align-items: center; justify-content: space-between; gap: .4rem; }
	.sys-name { font-size: var(--text-xs); font-weight: 750; color: var(--ink); }
	.sys-markers { display: grid; gap: .2rem; font-size: var(--text-xs); color: var(--ink-2); }
	.sys-m-row { display: flex; justify-content: space-between; gap: .5rem; }
	.sys-foot { font-size: .7rem; font-weight: 650; color: var(--accent-ink); }
	.care-pills { display: flex; flex-wrap: wrap; gap: .4rem; }
	.care-pill {
		font-size: var(--text-xs); padding: .28rem .65rem; border-radius: 999px;
		border: 1px solid var(--line); background: var(--panel-2); color: var(--ink);
	}
	.care-cond { border-color: color-mix(in srgb, var(--warn) 35%, var(--line)); }
	.care-med { border-color: color-mix(in srgb, var(--accent) 35%, var(--line)); }

	.bio-systems { display: grid; gap: var(--space-4); }
	.bio-table-wrap { overflow-x: auto; }
	.bio-table { width: 100%; border-collapse: collapse; font-size: var(--text-xs); }
	.bio-table th, .bio-table td {
		padding: .5rem .65rem; border-bottom: 1px solid var(--line); text-align: left; vertical-align: middle;
	}
	.bio-table th { font-weight: 700; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; font-size: .68rem; }
	.bio-name { font-weight: 650; color: var(--ink); }
	.bio-val { font-variant-numeric: tabular-nums; white-space: nowrap; }
	.bio-prev { display: flex; align-items: center; gap: .4rem; font-variant-numeric: tabular-nums; white-space: nowrap; }
	.bio-ref { color: var(--muted); }

	.record-columns { display: grid; grid-template-columns: 1fr; gap: var(--space-4); align-items: start; }
	.record-columns.two-col { grid-template-columns: minmax(290px, 360px) minmax(0, 1fr); }
	.record-main { min-width: 0; display: grid; gap: var(--space-4); }
	@media (max-width: 960px) {
		.record-columns.two-col { grid-template-columns: 1fr; }
	}
	.attention-panel {
		position: sticky; top: var(--space-4);
		padding: var(--space-4); border: 1px solid color-mix(in srgb, var(--warn) 35%, var(--line));
		border-radius: var(--r-lg); background: var(--panel);
		display: grid; gap: var(--space-3);
	}
	@media (max-width: 960px) {
		.attention-panel { position: static; }
	}
	.attention-head { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); flex-wrap: wrap; }
	.attention-head h2 { margin: .1rem 0 0; font-size: 1rem; }
	.attention-eyebrow {
		font-size: .7rem; font-weight: 750; text-transform: uppercase; letter-spacing: .06em; color: var(--warn);
	}
	.attention-action { font-size: var(--text-xs); font-weight: 700; color: var(--accent-ink); text-decoration: none; }
	.attention-action:hover { text-decoration: underline; }
	.marker-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(185px, 1fr)); gap: .6rem; }
	.marker-card {
		padding: .65rem .75rem; border: 1px solid var(--line); border-radius: var(--r);
		background: var(--panel-2); display: grid; gap: .25rem;
	}
	.marker-card-high, .marker-card-low { border-color: color-mix(in srgb, var(--warn) 40%, var(--line)); }
	.mc-top { display: flex; align-items: center; justify-content: space-between; gap: .4rem; }
	.mc-name { font-size: var(--text-xs); font-weight: 700; color: var(--ink); }
	.mc-val { font-size: 1.05rem; font-weight: 750; font-variant-numeric: tabular-nums; color: var(--ink); }
	.mc-unit { font-size: var(--text-xs); font-weight: 500; color: var(--muted); }
	.mc-meta { display: flex; align-items: center; justify-content: space-between; gap: .4rem; font-size: .72rem; color: var(--muted); }
	.attention-highlights { list-style: none; margin: 0; padding: 0; display: grid; gap: .35rem; }
	.ah-item {
		display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: baseline; column-gap: .45rem; row-gap: .2rem;
		padding: .45rem .65rem; border-radius: var(--r); background: var(--panel-2);
		border-left: 3px solid var(--accent); font-size: var(--text-xs);
	}
	.ah-item.ah-flag { border-left-color: var(--danger); background: color-mix(in srgb, var(--danger-soft) 55%, var(--panel-2)); }
	.ah-badge { font-weight: 750; text-transform: uppercase; font-size: .68rem; color: var(--accent-ink); }
	.ah-item.ah-flag .ah-badge { color: var(--danger); }
	.ah-text { grid-column: 1 / -1; color: var(--ink); line-height: 1.45; }
	.ah-src { color: var(--muted); font-size: .7rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

	.markers { margin-bottom: var(--space-3); }
	.marker {
		display: flex; align-items: center; flex-wrap: wrap; gap: .5rem; padding: var(--space-2) var(--space-3);
		background: var(--panel-2); border-radius: var(--r); font-size: var(--text-sm);
	}
	.marker-name { font-weight: 650; }
	.marker-value { font-variant-numeric: tabular-nums; color: var(--ink-2); }
	.trend { font-size: var(--text-xs); font-weight: 650; color: var(--muted); }
	.trend-rising { color: var(--warn); }
	.trend-falling { color: var(--accent-ink); }

	.summary-grid {
		display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
		gap: var(--space-3); margin-bottom: var(--space-5);
	}
	.summary-card {
		display: flex; flex-direction: column; align-items: flex-start; gap: .15rem;
		padding: var(--space-3); border: 1px solid var(--line); border-radius: var(--r);
		background: var(--panel); cursor: pointer; text-align: left;
		transition: border-color .12s, background .12s;
	}
	.summary-card:hover { border-color: var(--accent-ink); background: var(--panel-2); }
	.summary-card.warn { border-color: color-mix(in srgb, var(--warn) 45%, var(--line)); }
	.sc-num { font-size: 1.25rem; font-weight: 750; color: var(--ink); font-variant-numeric: tabular-nums; }
	.sc-label { font-size: var(--text-xs); color: var(--muted); font-weight: 600; }

	.card-section {
		padding: var(--space-4); border: 1px solid var(--line); border-radius: var(--r-lg);
		background: var(--panel);
	}
	.section-head {
		display: flex; align-items: center; justify-content: space-between; gap: var(--space-3);
		flex-wrap: wrap; margin-bottom: var(--space-3);
	}
	.section-head h2 { margin: 0; }
	.compact-list { list-style: none; margin: 0; padding: 0; display: grid; gap: .45rem; }
	.compact-row {
		display: flex; align-items: center; justify-content: space-between; gap: .6rem; flex-wrap: wrap;
		padding: .5rem .7rem; border: 1px solid var(--line); border-radius: var(--r); background: var(--panel-2);
	}
	.row-meta { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; }

	.intake-summary {
		display: flex; align-items: center; justify-content: space-between; gap: .5rem;
		cursor: pointer; font-weight: 700; font-size: var(--text-sm); color: var(--ink);
		list-style: none;
	}
	.intake-summary::-webkit-details-marker { display: none; }

	.record-toolbar {
		display: flex; align-items: center; justify-content: space-between; gap: var(--space-3);
		flex-wrap: wrap; margin-bottom: var(--space-4);
	}
	.filter-pills { display: flex; gap: .35rem; flex-wrap: wrap; }
	.filter-pills button {
		border: 1px solid var(--line); background: var(--panel); color: var(--muted);
		border-radius: 999px; padding: .3rem .7rem; font: inherit; font-size: var(--text-xs);
		font-weight: 600; cursor: pointer;
	}
	.filter-pills button.on {
		background: var(--accent-soft, #eef2ff); color: var(--accent-ink);
		border-color: color-mix(in srgb, var(--accent) 30%, transparent);
	}
	.record-actions { display: flex; gap: .45rem; flex-wrap: wrap; }

	.markers-panel { margin-bottom: var(--space-4); display: grid; gap: .45rem; }
	.markers-subhead { font-size: var(--text-xs); font-weight: 700; color: var(--warn); text-transform: uppercase; letter-spacing: .04em; }
	.toggle-markers-btn, .show-more-btn {
		justify-self: start; border: none; background: none; padding: .2rem 0;
		color: var(--accent-ink); font: inherit; font-size: var(--text-xs); font-weight: 650;
		cursor: pointer;
	}
	.toggle-markers-btn:hover, .show-more-btn:hover { text-decoration: underline; }
	.normal-markers { margin-top: .25rem; }
</style>
