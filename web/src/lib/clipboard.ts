/**
 * Copy text to the system clipboard, falling back to a temporary textarea +
 * `document.execCommand('copy')` when `navigator.clipboard` is unavailable
 * (e.g. non-HTTPS origins) or rejects (e.g. Safari/dialog focus restrictions).
 */
export async function copyToClipboard(text: string): Promise<boolean> {
	if (!text) return false;
	if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
		try {
			await navigator.clipboard.writeText(text);
			return true;
		} catch {
			// Fall through to execCommand fallback
		}
	}
	if (typeof document === 'undefined') return false;
	const ta = document.createElement('textarea');
	ta.value = text;
	ta.setAttribute('readonly', '');
	ta.style.position = 'fixed';
	ta.style.top = '-9999px';
	ta.style.opacity = '0';
	document.body.appendChild(ta);
	ta.select();
	ta.setSelectionRange(0, text.length);
	let ok = false;
	try {
		ok = document.execCommand('copy');
	} catch {
		ok = false;
	} finally {
		document.body.removeChild(ta);
	}
	return ok;
}
