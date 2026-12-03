// Client-side SSE reader for POST /api/me/consult (specs/v3/08-api.md#live-progress-stream).
// EventSource can't send a POST body, so this reads the fetch() ReadableStream
// directly and parses `data: {...}\n\n` frames.
import { PUBLIC_API_BASE } from '$env/static/public';

export type ConsultEvent =
	| { event: 'agent_start'; agent: string }
	| {
			// Two shapes share this event: sent once per hop right before the
			// (often 60-100s+) relevance-judging call, with only `checking`
			// set — the sources about to be considered; and once per hop
			// after it completes, with `candidates`/`relevant`/`accumulated`/
			// `duration_s`/`kept` set — the sources actually kept. Branch on
			// which fields are present, not on a separate event name.
			event: 'agent_progress';
			agent: string;
			hop: number;
			max_depth: number;
			checking?: string[];
			candidates?: number;
			relevant?: number;
			accumulated?: number;
			duration_s?: number;
			kept?: string[];
	  }
	| { event: 'agent_done'; agent: string; input_tokens: number; output_tokens: number; duration_s: number }
	| { event: 'answer_delta'; text: string }
	// Raw, unverified chain-of-thought from the Reasoner, when the active
	// model exposes one — never checked against evidence, never part of
	// the answer. Render it distinctly and never persist it.
	| { event: 'reasoning_delta'; text: string }
	| {
			event: 'result';
			session_id: string;
			answer: string;
			check: { verdict: string; unsupported?: string[] } | null;
			revised: boolean;
			sources: unknown[];
			librarian: { reasoning: string; considered: number; opened: unknown[]; truncated: number };
			total_input_tokens: number;
			total_output_tokens: number;
			step_times: Record<string, number>;
			total_time_s: number;
	  }
	| { event: 'error'; message: string };

export type RetrievalMode = 'deep_research' | 'general_lookup' | 'turbo';

export async function* streamConsult(
	clientId: string,
	question: string,
	sessionId?: string,
	signal?: AbortSignal,
	retrievalMode: RetrievalMode = 'general_lookup',
	folder = '',
	topic = '',
	images: string[] = []
): AsyncGenerator<ConsultEvent> {
	// `signal` lets the caller stop reading (e.g. on navigating away) so the
	// browser closes the connection — the backend's StreamingResponse then
	// stops being advanced past its next yield, so no *further* Anthropic
	// calls in the pipeline start. Whichever single call was already in
	// flight at that moment still finishes server-side; a generator can't be
	// interrupted mid-await. Previously there was no way to stop this at all
	// (specs/v4/04-known-issues.md#m4).
	const res = await fetch(`${PUBLIC_API_BASE}/api/me/consult`, {
		method: 'POST',
		credentials: 'include',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({
			client_id: clientId,
			question,
			session_id: sessionId || undefined,
			retrieval_mode: retrievalMode,
			folder: folder || undefined,
			topic: topic || undefined,
			images: images.length ? images : undefined
		}),
		signal
	});
	if (!res.ok || !res.body) {
		const body = await res.json().catch(() => ({}));
		throw new Error(body?.detail?.message || body?.detail || res.statusText);
	}
	const reader = res.body.getReader();
	const decoder = new TextDecoder();
	let buf = '';
	for (;;) {
		const { value, done } = await reader.read();
		if (done) break;
		buf += decoder.decode(value, { stream: true });
		let idx: number;
		while ((idx = buf.indexOf('\n\n')) !== -1) {
			const frame = buf.slice(0, idx);
			buf = buf.slice(idx + 2);
			const line = frame.split('\n').find((l) => l.startsWith('data: '));
			if (!line) continue;
			try {
				yield JSON.parse(line.slice(6)) as ConsultEvent;
			} catch {
				/* skip malformed frame */
			}
		}
	}
}
