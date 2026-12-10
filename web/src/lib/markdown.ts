// Renders Reasoner answer text (Markdown, with [1]/[2] citation markers)
// as sanitized HTML for {@html}. The markers themselves are the LLM's
// internal way of pointing at a numbered source — never shown as-is; each
// one is replaced with a clickable chip carrying that source's own title
// instead. Done *after* sanitizing, so DOMPurify never has to be told to
// allow button/data-* attributes for arbitrary LLM-generated content.
import { marked } from 'marked';
import DOMPurify from 'dompurify';

marked.setOptions({ breaks: true, gfm: true });

// The Reasoner sometimes groups several citations into one bracket
// ("[1, 3]") instead of one bracket each ("[1][3]") — matching only
// "[1]"-shaped brackets would silently leave those un-clickable. Matches
// a whole bracket group, then turns each number inside it into its own
// button.
const CITE_GROUP = /\[(\d+(?:\s*,\s*\d+)*)\]/g;


// Consult Draft Editor: an AI-drafted document is saved as plain HTML
// (session_documents.content), not re-rendered from Markdown + a live
// sources array the way a chat turn is — so a citation chip inserted into
// the document must carry its own resolved document_id/locator baked into
// its HTML at insertion time, not just the ephemeral [1] label a reload
// could no longer resolve. Same CITE_GROUP matching as renderAnswerHtml,
// different output shape: a plain numbered superscript (reading order,
// first appearance = 1) rather than the source's title inline, with the
// full titles collected into a References list appended at the end — the
// citation-heavy style a finalized clinical document/PDF actually wants,
// as opposed to the chat thread's inline title chips (renderAnswerHtml,
// unchanged — a live conversation reads better with the title right
// there, not a number sending you to the bottom of an ever-growing page).
export function resolveCitationsForDocument(
	text: string,
	sources: { label: string; document_id: string | null; locator: string; title: string }[]
): string {
	const byLabel = new Map(sources.map((s) => [s.label, s]));
	const numberBySource = new Map<string, number>();
	const refs: { number: number; title: string }[] = [];

	// Strip any LLM-authored References section so we never end up with two
	// References blocks when the canonical one is appended below.
	const cleanedText = text.replace(/\n+#{1,4}\s*References\b[\s\S]*$/i, '').trimEnd();
	const html = DOMPurify.sanitize(marked.parse(cleanedText, { async: false }) as string)
		.replace(/<div class="references">[\s\S]*?<\/div>\s*$/i, '');

	const withCitations = html.replace(CITE_GROUP, (_match, group: string) => {
		const seenInGroup = new Set<number>();
		const out: string[] = [];
		for (const raw of group.split(',')) {
			const label = raw.trim();
			if (!/^\d+$/.test(label)) {
				out.push(raw);
				continue;
			}
			const s = byLabel.get(label);
			if (!s) continue;
			const sourceKey = s.document_id || s.title;
			let n = numberBySource.get(sourceKey);
			if (n === undefined) {
				n = refs.length + 1;
				numberBySource.set(sourceKey, n);
				refs.push({ number: n, title: s.title });
			}
			if (seenInGroup.has(n)) continue;
			seenInGroup.add(n);
			const docAttr = s.document_id ? ` data-doc-id="${s.document_id}"` : '';
			out.push(`<sup class="cite" data-locator="${s.locator ?? ''}"${docAttr}>${n}</sup>`);
		}
		return out.join('');
	});

	if (!refs.length) return withCitations;
	const list = refs.map((r) => `<li>${escapeHtml(r.title)}</li>`).join('');
	return `${withCitations}<div class="references"><h3>References</h3><ol>${list}</ol></div>`;
}

function escapeHtml(s: string): string {
	return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);
}

export function renderAnswerHtml(text: string, sourceTitles: Map<string, string> = new Map()): string {
	const html = DOMPurify.sanitize(marked.parse(text, { async: false }) as string);
	return html.replace(CITE_GROUP, (_match, group: string) => {
		return group
			.split(',')
			.map((raw: string) => {
				const label = raw.trim();
				if (!/^\d+$/.test(label)) return raw;
				const title = sourceTitles.get(label);
				if (title === undefined) return '';
				// Just the citation number, not the source's title inline —
				// found live, 2026-12-02: a truncated-title chip sitting mid-
				// sentence read as clutter and broke the sentence's flow.
				// The full title is still one hover away via `title=`, same
				// as a footnote/reference number in print.
				return `<sup><button type="button" class="cite" data-cite="${label}" title="${escapeHtml(title)}">${label}</button></sup>`;
			})
			.join(' ');
	});
}
