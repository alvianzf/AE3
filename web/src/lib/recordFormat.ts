/**
 * Formats raw/flattened client record text (such as PDF-extracted lab tables
 * or clinical session summaries) into clean Markdown so tables, headings, and
 * paragraphs render legibly in both Client Record and Consult.
 */

const LAB_ROW_RE =
	/\b([A-Za-z][A-Za-z0-9\-\/().% ]{1,34}?)\s+([<>]?\d+(?:[.,]\d+)?)\s+([A-Za-z0-9^/%*µμ.\-]+(?:\/[A-Za-z0-9^]+)?)\s+(\d+(?:[.,]\d+)?\s*[-–]\s*\d+(?:[.,]\d+)?|[<>]\s*\d+(?:[.,]\d+)?)/g;

const KNOWN_SECTIONS = [
	'Complete Blood Count (CBC)',
	'Complete Blood Count',
	'Biochemistry',
	'Lipid Panel',
	'Thyroid Panel',
	'Liver Function',
	'Kidney Function',
	'Electrolytes',
	'Hormone Panel',
	'Blood test review and what to focus on:',
	'Key takeaways:'
];

export function formatClientRecordMarkdown(raw: string): string {
	const input = (raw ?? '').replace(/\r\n/g, '\n').trim();
	if (!input) return '';

	// Already structured Markdown (tables, headings, or multi-paragraph)? Keep intact.
	if (/^\s*\|.+\|\s*$/m.test(input) || /^#{1,4}\s/m.test(input) || input.includes('\n\n')) {
		return input;
	}

	let body = input;
	let headerLine = '';

	// Extract uploaded-file prefix: "filename.pdf (uploaded test result): ..."
	const uploadMatch = body.match(/^([^\n:]+?\.(?:pdf|png|jpg|jpeg|txt|csv))\s*\(([^)]+)\):\s*(.*)$/is);
	if (uploadMatch) {
		const [, fileName, tag, rest] = uploadMatch;
		headerLine = `**${fileName.trim()}** · *${tag.trim()}*`;
		body = rest.trim();
	}

	// Strip noisy raw table header labels BEFORE matching lab rows so they
	// don't get absorbed into the first test name (e.g. "name Result Unit Normal Range WBC").
	body = body.replace(/\b(?:Test\s+name|Parameter|Analyte|Test)\s+Result\s+Unit\s+(?:Normal\s+Range|Ref(?:erence)?\s*Range)\b/gi, ' ').replace(/\s{2,}/g, ' ').trim();

	// Detect flat lab-table rows: "<Test> <Value> <Unit> <Normal Range>"
	const labMatches = Array.from(body.matchAll(LAB_ROW_RE));
	if (labMatches.length >= 3) {
		const parts: string[] = [];
		if (headerLine) parts.push(headerLine);

		const firstIdx = labMatches[0].index ?? 0;
		let preamble = body.slice(0, firstIdx).trim();

		// Clean common flat header markers and demographic boilerplate in preamble
		preamble = preamble
			.replace(/\bSURNAME\b[\s\S]*?\bTELEPHONE\b\s*[+\d\s()-]{6,}/gi, '')
			.trim();
		for (const sec of KNOWN_SECTIONS) {
			if (preamble.includes(sec)) {
				preamble = preamble.replace(sec, `\n\n#### ${sec.replace(/:$/, '')}`);
			}
		}
		if (preamble) parts.push(preamble);

		const tableLines = [
			'| Test | Result | Unit | Normal Range |',
			'|---|---|---|---|'
		];
		let lastEnd = firstIdx;
		for (const m of labMatches) {
			const idx = m.index ?? 0;
			const test = m[1].replace(/\|/g, '/').trim();
			const val = m[2].trim();
			const unit = m[3].replace(/\|/g, '/').trim();
			const range = m[4].trim();
			tableLines.push(`| ${test} | **${val}** | ${unit} | ${range} |`);
			lastEnd = idx + m[0].length;
		}
		let trailing = body.slice(lastEnd).trim();
		// Handle a truncated final row at the end of a lab excerpt (e.g. "PLT 266.0")
		const danglingRow = trailing.match(/^([A-Za-z][A-Za-z0-9\-\/().% ]{1,24}?)\s+([<>]?\d+(?:[.,]\d+)?)(?:\s+([A-Za-z0-9^/%*µμ.\-]+(?:\/[A-Za-z0-9^]+)?))?$/);
		if (danglingRow) {
			const [, dTest, dVal, dUnit] = danglingRow;
			tableLines.push(`| ${dTest.trim()} | **${dVal.trim()}** | ${(dUnit ?? '—').trim()} | — |`);
			trailing = '';
		}
		parts.push(tableLines.join('\n'));

		if (trailing) {
			parts.push(formatFlatProse(trailing));
		}
		return parts.join('\n\n');
	}

	// Flat clinical prose / letter: break into scannable paragraphs
	const formattedBody = formatFlatProse(body);
	return headerLine ? `${headerLine}\n\n${formattedBody}` : formattedBody;
}

function formatFlatProse(text: string): string {
	let s = text.trim();
	if (!s) return '';

	// Add heading breaks for known clinical headers
	for (const sec of KNOWN_SECTIONS) {
		if (s.includes(sec)) {
			s = s.replace(sec, `\n\n#### ${sec.replace(/:$/, '')}\n\n`);
		}
	}

	// If still one long single-line block (> 280 chars without newlines), split every ~2 sentences
	if (!s.includes('\n') && s.length > 280) {
		const sentences = s.split(/(?<=[.!?])\s+(?=[A-ZÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ])/);
		const paras: string[] = [];
		let buf: string[] = [];
		let bufLen = 0;
		for (const sent of sentences) {
			buf.push(sent);
			bufLen += sent.length;
			if (buf.length >= 2 && bufLen >= 220) {
				paras.push(buf.join(' '));
				buf = [];
				bufLen = 0;
			}
		}
		if (buf.length) paras.push(buf.join(' '));
		return paras.join('\n\n');
	}

	return s;
}
