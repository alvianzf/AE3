/**
 * Fuzzy search matching across one or more text fields.
 * Tolerates typos (bounded Levenshtein distance), partial prefixes
 * (e.g. "Sara G" -> "Sara Gottfried"), and slightly misspelled names.
 */

function levenshtein(a: string, b: string, maxDist: number): number {
	const la = a.length;
	const lb = b.length;
	if (Math.abs(la - lb) > maxDist) return maxDist + 1;
	if (la === 0) return lb;
	if (lb === 0) return la;

	const prev = new Array<number>(lb + 1);
	const curr = new Array<number>(lb + 1);
	for (let j = 0; j <= lb; j++) prev[j] = j;

	for (let i = 1; i <= la; i++) {
		curr[0] = i;
		let rowMin = curr[0];
		const ca = a.charCodeAt(i - 1);
		for (let j = 1; j <= lb; j++) {
			const cost = ca === b.charCodeAt(j - 1) ? 0 : 1;
			const v = Math.min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost);
			curr[j] = v;
			if (v < rowMin) rowMin = v;
		}
		if (rowMin > maxDist) return maxDist + 1;
		for (let j = 0; j <= lb; j++) prev[j] = curr[j];
	}
	return prev[lb];
}

function isSubsequence(needle: string, target: string): boolean {
	let ni = 0;
	for (let ti = 0; ti < target.length && ni < needle.length; ti++) {
		if (target.charCodeAt(ti) === needle.charCodeAt(ni)) ni++;
	}
	return ni === needle.length;
}

function tokenMatchesWords(tok: string, combined: string, words: string[]): boolean {
	if (combined.includes(tok)) return true;
	if (words.some((w) => w.startsWith(tok))) return true;
	if (tok.length >= 3 && words.some((w) => w.length >= 3 && tok.startsWith(w))) return true;
	const maxDist = tok.length >= 6 ? 2 : tok.length >= 3 ? 1 : 0;
	if (maxDist > 0) {
		for (const w of words) {
			if (w.length < 3) continue;
			if (levenshtein(tok, w, maxDist) <= maxDist) return true;
		}
	}
	if (tok.length >= 3 && combined.length <= 80 && isSubsequence(tok, combined.replace(/\s+/g, ''))) {
		return true;
	}
	return false;
}

export function fuzzyMatch(query: string, ...fields: (string | null | undefined)[]): boolean {
	const q = query.trim().toLowerCase();
	if (!q) return true;
	const combined = fields
		.filter((f): f is string => typeof f === 'string' && f.trim().length > 0)
		.join(' ')
		.toLowerCase();
	if (!combined) return false;
	if (combined.includes(q)) return true;

	const tokens = q.match(/[a-z0-9]+/g) ?? [];
	if (tokens.length === 0) return combined.includes(q);
	const words = combined.match(/[a-z0-9]+/g) ?? [];
	if (words.length === 0) return false;

	let hits = 0;
	for (const tok of tokens) {
		if (tokenMatchesWords(tok, combined, words)) hits++;
	}
	if (tokens.length <= 2) return hits === tokens.length;
	return hits >= Math.ceil(tokens.length * 0.7);
}
