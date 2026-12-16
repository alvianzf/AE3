// Shared "Ask the Library" conversation state — supports multiple
// independent conversation threads (like ChatGPT/Claude/Gemini) while
// starting fresh on new searches unless a user explicitly selects a thread.
import { del, get } from '$lib/api';
import { streamLibraryChat, type LibraryRetrievalMode } from '$lib/libraryChatStream';

export const AGENT_LABELS: Record<string, string> = {
	lookup: 'Searching',
	discover: 'Finding sources',
	traversal: 'Connecting the dots',
	reasoner: 'Answering',
	checker: 'Checking the facts'
};

export const EXAMPLES = [
	'Optimal functional range for ferritin & iron markers',
	'DUTCH 16-OH-E1 & estrogen detoxification pathways',
	'TSH & free T3 functional targets vs conventional ranges',
	'Oral iron cautions in gut dysbiosis'
];

export interface LibraryThread {
	thread_id: string;
	title: string;
	last_question: string;
	turn_count: number;
	updated_at: string;
}

let turns = $state<any[]>([]);
let threads = $state<LibraryThread[]>([]);
let activeThreadId = $state<string | null>(null);
let loadedHistory = $state(false);
let loadingThread = $state(false);
let question = $state('');
let images = $state<string[]>([]);
let asking = $state(false);
let expanded = $state(false);
let retrievalMode = $state<LibraryRetrievalMode>('general_lookup');
let steps = $state<{ agent: string; status: 'running' | 'done' | 'error'; progress?: string }[]>([]);
let streamingAnswer = $state('');
let streamingThinking = $state('');
let abortController: AbortController | null = null;

async function loadHistory(force = false) {
	if (loadedHistory && !force) return;
	try {
		threads = await get(fetch, '/me/library-chat/threads');
	} catch {
		/* dashboard/modal still work with empty history if this fails */
	} finally {
		loadedHistory = true;
	}
}

function open() {
	expanded = true;
	loadHistory();
}

async function selectThread(threadId: string) {
	if (asking) return;
	activeThreadId = threadId;
	expanded = true;
	loadingThread = true;
	streamingAnswer = '';
	streamingThinking = '';
	try {
		turns = await get(fetch, `/me/library-chat?thread_id=${encodeURIComponent(threadId)}`);
	} catch {
		turns = [];
	} finally {
		loadingThread = false;
	}
	loadHistory();
}

async function deleteThread(threadId: string, e?: Event) {
	e?.stopPropagation();
	try {
		await del(fetch, `/me/library-chat/threads/${encodeURIComponent(threadId)}`);
		threads = threads.filter((t) => t.thread_id !== threadId);
		if (activeThreadId === threadId) {
			startFresh();
		}
	} catch {
		/* ignore */
	}
}

function startFresh() {
	if (asking) return;
	activeThreadId = null;
	turns = [];
	streamingAnswer = '';
	streamingThinking = '';
}

function close() {
	expanded = false;
}

function reset() {
	turns = [];
	threads = [];
	activeThreadId = null;
	loadedHistory = false;
	loadingThread = false;
	question = '';
	images = [];
	asking = false;
	expanded = false;
	steps = [];
	streamingAnswer = '';
	streamingThinking = '';
	abortController?.abort();
	abortController = null;
}

function useExample(text: string) {
	question = text;
}

function addImages(urls: string[]) {
	if (!urls.length) return;
	images = [...images, ...urls].slice(0, 4);
}

function removeImage(idx: number) {
	images = images.filter((_, i) => i !== idx);
}

async function ask(e?: Event) {
	e?.preventDefault();
	if ((!question.trim() && images.length === 0) || asking) return;
	const askedQuestion = question;
	const askedImages = [...images];
	question = '';
	images = [];
	asking = true;
	expanded = true;
	steps = [];
	streamingAnswer = '';
	streamingThinking = '';
	abortController = new AbortController();
	let gotResult = false;
	try {
		const shouldContinue = Boolean(activeThreadId) || turns.length > 0;
		for await (const ev of streamLibraryChat(
			askedQuestion,
			retrievalMode,
			abortController.signal,
			'',
			'',
			shouldContinue,
			activeThreadId,
			askedImages
		)) {
			if (ev.event === 'agent_start') {
				steps = [...steps, { agent: ev.agent, status: 'running' }];
			} else if (ev.event === 'agent_progress') {
				const progress = ev.checking
					? `hop ${ev.hop}/${ev.max_depth} · checking ${ev.checking.length} source${ev.checking.length === 1 ? '' : 's'}…`
					: `hop ${ev.hop}/${ev.max_depth} · ${ev.relevant}/${ev.candidates} relevant`;
				steps = steps.map((s) => (s.agent === ev.agent && s.status === 'running' ? { ...s, progress } : s));
			} else if (ev.event === 'agent_done') {
				steps = steps.map((s) => (s.agent === ev.agent && s.status === 'running' ? { ...s, status: 'done' } : s));
			} else if (ev.event === 'reasoning_delta') {
				streamingThinking += ev.text;
			} else if (ev.event === 'answer_delta') {
				streamingThinking = '';
				streamingAnswer += ev.text;
			} else if (ev.event === 'result') {
				gotResult = true;
				if (ev.thread_id) activeThreadId = ev.thread_id;
				turns = [...turns, ev];
				streamingAnswer = '';
				streamingThinking = '';
				loadHistory(true);
			} else if (ev.event === 'error') {
				steps = steps.map((s) => (s.status === 'running' ? { ...s, status: 'error' } : s));
				streamingAnswer = `_${ev.message}_`;
				streamingThinking = '';
			}
		}
		if (!gotResult && !streamingAnswer) {
			streamingAnswer = '_Something went wrong. Try asking again._';
		}
	} catch (err: any) {
		if (err?.name !== 'AbortError') streamingAnswer = `_${err.message}_`;
	} finally {
		asking = false;
		steps = [];
		streamingThinking = '';
		abortController = null;
	}
}

export const askLibrary = {
	get turns() { return turns; },
	get threads() { return threads; },
	get activeThreadId() { return activeThreadId; },
	get loadedHistory() { return loadedHistory; },
	get loadingThread() { return loadingThread; },
	get question() { return question; },
	set question(v: string) { question = v; },
	get images() { return images; },
	set images(v: string[]) { images = v.slice(0, 4); },
	get asking() { return asking; },
	get expanded() { return expanded; },
	get retrievalMode() { return retrievalMode; },
	set retrievalMode(v: LibraryRetrievalMode) { retrievalMode = v; },
	get steps() { return steps; },
	get streamingAnswer() { return streamingAnswer; },
	get streamingThinking() { return streamingThinking; },
	loadHistory,
	open,
	selectThread,
	deleteThread,
	startFresh,
	close,
	useExample,
	addImages,
	removeImage,
	ask,
	reset
};
