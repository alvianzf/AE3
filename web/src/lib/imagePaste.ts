/**
 * Shared clipboard-paste and file-picker image helper for Ask the Library
 * and Consult composers. Converts pasted/selected images into base64 data URLs
 * (capped at 4 images, 10MB each).
 */

const MAX_IMAGES = 4;
const MAX_BYTES = 10 * 1024 * 1024;

function readFileAsDataUrl(file: File): Promise<string | null> {
	if (!file.type.startsWith('image/') || file.size > MAX_BYTES) {
		return Promise.resolve(null);
	}
	return new Promise((resolve) => {
		const reader = new FileReader();
		reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : null);
		reader.onerror = () => resolve(null);
		reader.readAsDataURL(file);
	});
}

export async function extractPastedImages(e: ClipboardEvent, currentCount = 0): Promise<string[]> {
	const items = e.clipboardData?.items;
	if (!items || currentCount >= MAX_IMAGES) return [];
	const files: File[] = [];
	for (const item of items) {
		if (item.kind === 'file' && item.type.startsWith('image/')) {
			const f = item.getAsFile();
			if (f) files.push(f);
		}
	}
	if (!files.length) return [];
	e.preventDefault();
	const remaining = MAX_IMAGES - currentCount;
	const urls = await Promise.all(files.slice(0, remaining).map(readFileAsDataUrl));
	return urls.filter((u): u is string => Boolean(u));
}

export async function readImageFiles(fileList: FileList | File[] | null, currentCount = 0): Promise<string[]> {
	if (!fileList || currentCount >= MAX_IMAGES) return [];
	const remaining = MAX_IMAGES - currentCount;
	const files = Array.from(fileList).slice(0, remaining);
	const urls = await Promise.all(files.map(readFileAsDataUrl));
	return urls.filter((u): u is string => Boolean(u));
}
