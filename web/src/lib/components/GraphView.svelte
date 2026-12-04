<script lang="ts">
	import { onMount } from 'svelte';
	import { get } from '$lib/api';
	import Icon from './Icon.svelte';

	export interface GraphNode {
		id: string;
		label: string;
		group?: string;
		size?: number;
		degree?: number;
		mentions?: number;
		documents?: number;
		dataScore?: number;
		[key: string]: any;
	}

	export interface GraphEdge {
		source: string;
		target: string;
		label?: string;
	}

	export function calcNodeRadius(node: {
		size?: number;
		mentions?: number;
		degree?: number;
		documents?: number;
		dataScore?: number;
	}): number {
		if (typeof node.size === 'number' && !isNaN(node.size)) return node.size;
		const mentions = Number(node.mentions ?? 0);
		const degree = Number(node.degree ?? 0);
		const documents = Number(node.documents ?? 0);
		const score = Number(node.dataScore ?? mentions + degree + documents);
		return 2.4 + Math.min(28, Math.pow(Math.max(0, score - 1), 0.55) * 1.6);
	}

	interface DistrictMeta {
		key: string;
		label: string;
		top: string;
		left: string;
		right: string;
		roofRim: string;
		plaza: string;
		plazaBorder: string;
		accent: string;
	}

	const DISTRICTS: Record<string, DistrictMeta> = {
		hormone: {
			key: 'hormone',
			label: 'Hormones & Labs',
			top: '#818cf8',
			left: '#4338ca',
			right: '#6366f1',
			roofRim: '#c7d2fe',
			plaza: '#eef2ff',
			plazaBorder: '#c7d2fe',
			accent: '#4f46e5'
		},
		condition: {
			key: 'condition',
			label: 'Conditions',
			top: '#fb7185',
			left: '#be123c',
			right: '#e11d48',
			roofRim: '#fecdd3',
			plaza: '#fff1f2',
			plazaBorder: '#fecdd3',
			accent: '#e11d48'
		},
		symptom: {
			key: 'symptom',
			label: 'Symptoms',
			top: '#fbbf24',
			left: '#b45309',
			right: '#d97706',
			roofRim: '#fde68a',
			plaza: '#fffbeb',
			plazaBorder: '#fde68a',
			accent: '#d97706'
		},
		intervention: {
			key: 'intervention',
			label: 'Therapeutics',
			top: '#34d399',
			left: '#047857',
			right: '#059669',
			roofRim: '#a7f3d0',
			plaza: '#ecfdf5',
			plazaBorder: '#a7f3d0',
			accent: '#059669'
		},
		physiology: {
			key: 'physiology',
			label: 'Physiology & Sites',
			top: '#38bdf8',
			left: '#0369a1',
			right: '#0284c7',
			roofRim: '#bae6fd',
			plaza: '#f0f9ff',
			plazaBorder: '#bae6fd',
			accent: '#0284c7'
		},
		other: {
			key: 'other',
			label: 'Clinical Concepts',
			top: '#94a3b8',
			left: '#475569',
			right: '#64748b',
			roofRim: '#cbd5e1',
			plaza: '#f8fafc',
			plazaBorder: '#cbd5e1',
			accent: '#475569'
		}
	};

	const DISTRICT_ORDER = ['hormone', 'condition', 'symptom', 'intervention', 'physiology', 'other'];

	function classifyDistrict(group?: string): string {
		const g = (group ?? '').toLowerCase();
		if (g.includes('hormone') || g.includes('chemical') || g.includes('substance') || g.includes('biomarker')) {
			return 'hormone';
		}
		if (g.includes('condition')) return 'condition';
		if (g.includes('symptom')) return 'symptom';
		if (
			g.includes('medication') ||
			g.includes('supplement') ||
			g.includes('herbal') ||
			g.includes('lifestyle') ||
			g.includes('procedure') ||
			g.includes('therapy')
		) {
			return 'intervention';
		}
		if (g.includes('physio') || g.includes('anatom') || g.includes('outcome')) {
			return 'physiology';
		}
		return 'other';
	}

	interface CityBuilding {
		node: GraphNode;
		district: string;
		gx: number;
		gy: number;
		heightPx: number;
		floors: number;
		footprint: number; // 0.56..0.78 of tile
	}

	interface DistrictBlock {
		key: string;
		meta: DistrictMeta;
		minX: number;
		maxX: number;
		minY: number;
		maxY: number;
		count: number;
	}

	interface RelatedDoc {
		id: string;
		title: string;
		grade: number;
		folder_path: string;
		mentions: number;
	}

	let {
		nodes,
		edges,
		onNodeClick
	}: {
		nodes: GraphNode[];
		edges: GraphEdge[];
		onNodeClick?: (node: GraphNode) => void;
	} = $props();

	let wrapEl = $state<HTMLDivElement>();
	let canvasEl = $state<HTMLCanvasElement>();
	let width = $state(920);
	let height = $state(600);
	let dpr = typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1;

	// Camera state (pan in screen px relative to canvas center, zoom scale, 90-deg rotation)
	let camX = $state(0);
	let camY = $state(0);
	let camZoom = $state(1.0);
	let rotation = $state<0 | 1 | 2 | 3>(0);

	// UI state
	let hoveredId = $state<string | null>(null);
	let selectedId = $state<string | null>(null);
	let searchQuery = $state('');
	let activeDistrict = $state<string>('all');
	let showAllHighways = $state(false);

	// Related documents cache & state
	let docsCache = new Map<string, RelatedDoc[]>();
	let relatedDocs = $state<RelatedDoc[]>([]);
	let docsLoading = $state(false);
	let docsError = $state('');

	// Isometric tile geometry
	const TILE_W = 68;
	const TILE_H = 34;

	// Build city layout whenever nodes change
	const city = $derived.by(() => {
		const grouped = new Map<string, GraphNode[]>();
		for (const k of DISTRICT_ORDER) grouped.set(k, []);
		for (const n of nodes) {
			const d = classifyDistrict(n.group);
			grouped.get(d)!.push(n);
		}
		for (const list of grouped.values()) {
			list.sort((a, b) => (b.dataScore ?? 0) - (a.dataScore ?? 0));
		}

		const nonEmpty = DISTRICT_ORDER.filter((k) => (grouped.get(k)?.length ?? 0) > 0);
		const colsPerDistrict = new Map<string, { cols: number; rows: number }>();
		for (const k of nonEmpty) {
			const cnt = grouped.get(k)!.length;
			const cols = Math.max(2, Math.ceil(Math.sqrt(cnt * 1.25)));
			const rows = Math.max(2, Math.ceil(cnt / cols));
			colsPerDistrict.set(k, { cols, rows });
		}

		// Arrange districts in a 3-column urban grid with wide avenues between blocks
		// and generous courtyard spacing (STEP) between buildings inside each cluster.
		const blocks: DistrictBlock[] = [];
		const buildings: CityBuilding[] = [];
		const STEP = 1.45;
		const GAP = 4.2;
		const gridCols = nonEmpty.length <= 2 ? nonEmpty.length : 3;

		let rowY = 0;
		for (let i = 0; i < nonEmpty.length; i += gridCols) {
			const rowKeys = nonEmpty.slice(i, i + gridCols);
			let maxRowH = 0;
			let curX = 0;
			for (const k of rowKeys) {
				const dim = colsPerDistrict.get(k)!;
				maxRowH = Math.max(maxRowH, dim.rows);
				const list = grouped.get(k)!;

				// Place highest-scoring buildings toward the center of the block
				const centerR = (dim.rows - 1) / 2;
				const centerC = (dim.cols - 1) / 2;
				const slots: Array<{ r: number; c: number; dist: number }> = [];
				for (let r = 0; r < dim.rows; r++) {
					for (let c = 0; c < dim.cols; c++) {
						slots.push({ r, c, dist: Math.hypot(r - centerR, c - centerC) });
					}
				}
				slots.sort((a, b) => a.dist - b.dist);

				const maxScore = Math.max(1, ...list.map((n) => Number(n.dataScore ?? 1)));
				list.forEach((n, idx) => {
					const slot = slots[idx];
					const scoreRatio = Math.pow(Math.max(0.05, Number(n.dataScore ?? 1) / maxScore), 0.52);
					const heightPx = Math.round(18 + scoreRatio * 108);
					const floors = Math.max(1, Math.round(heightPx / 12));
					const footprint = 0.56 + scoreRatio * 0.2;
					buildings.push({
						node: n,
						district: k,
						gx: curX + slot.c * STEP,
						gy: rowY + slot.r * STEP,
						heightPx,
						floors,
						footprint
					});
				});

				const spanX = (dim.cols - 1) * STEP;
				const spanY = (dim.rows - 1) * STEP;
				blocks.push({
					key: k,
					meta: DISTRICTS[k],
					minX: curX - 0.85,
					maxX: curX + spanX + 0.85,
					minY: rowY - 0.85,
					maxY: rowY + spanY + 0.85,
					count: list.length
				});
				curX += spanX + GAP;
			}
			rowY += (maxRowH - 1) * STEP + GAP;
		}

		// Compute city center in grid coordinates for clean 90-degree rotation
		let minX = Infinity,
			maxX = -Infinity,
			minY = Infinity,
			maxY = -Infinity;
		for (const b of blocks) {
			minX = Math.min(minX, b.minX);
			maxX = Math.max(maxX, b.maxX);
			minY = Math.min(minY, b.minY);
			maxY = Math.max(maxY, b.maxY);
		}
		const cx = Number.isFinite(minX) ? (minX + maxX) / 2 : 0;
		const cy = Number.isFinite(minY) ? (minY + maxY) / 2 : 0;

		return { buildings, blocks, cx, cy };
	});

	const buildingById = $derived.by(() => {
		const m = new Map<string, CityBuilding>();
		for (const b of city.buildings) m.set(b.node.id, b);
		return m;
	});

	// Aggregate edges per node pair so 6,005 multi-edges become clean unique neighbor links
	const adjacency = $derived.by(() => {
		const map = new Map<string, Array<{ neighborId: string; rels: string[]; count: number }>>();
		const pairMap = new Map<string, Map<string, Set<string>>>();
		const counts = new Map<string, Map<string, number>>();

		for (const e of edges) {
			if (!buildingById.has(e.source) || !buildingById.has(e.target) || e.source === e.target) continue;
			const rel = e.label || 'RELATED';
			for (const [a, b] of [
				[e.source, e.target],
				[e.target, e.source]
			]) {
				if (!pairMap.has(a)) pairMap.set(a, new Map());
				if (!counts.has(a)) counts.set(a, new Map());
				const pm = pairMap.get(a)!;
				const cm = counts.get(a)!;
				if (!pm.has(b)) pm.set(b, new Set());
				pm.get(b)!.add(rel);
				cm.set(b, (cm.get(b) ?? 0) + 1);
			}
		}

		for (const [a, pm] of pairMap.entries()) {
			const cm = counts.get(a)!;
			const arr = Array.from(pm.entries()).map(([neighborId, relSet]) => ({
				neighborId,
				rels: Array.from(relSet),
				count: cm.get(neighborId) ?? 1
			}));
			arr.sort((x, y) => y.count - x.count);
			map.set(a, arr);
		}
		return map;
	});

	const focusId = $derived(hoveredId ?? selectedId);
	const selectedBuilding = $derived(selectedId ? buildingById.get(selectedId) ?? null : null);
	const hoveredBuilding = $derived(hoveredId ? buildingById.get(hoveredId) ?? null : null);

	const focusNeighbors = $derived.by(() => {
		if (!focusId) return new Set<string>();
		const list = adjacency.get(focusId) ?? [];
		return new Set(list.slice(0, 14).map((x) => x.neighborId));
	});

	const searchMatches = $derived.by(() => {
		const q = searchQuery.trim().toLowerCase();
		if (!q) return [];
		return city.buildings
			.filter((b) => b.node.label.toLowerCase().includes(q))
			.slice(0, 8);
	});

	function rotateGrid(gx: number, gy: number): { rx: number; ry: number } {
		const dx = gx - city.cx;
		const dy = gy - city.cy;
		if (rotation === 1) return { rx: -dy, ry: dx };
		if (rotation === 2) return { rx: -dx, ry: -dy };
		if (rotation === 3) return { rx: dy, ry: -dx };
		return { rx: dx, ry: dy };
	}

	function gridToScreen(gx: number, gy: number): { x: number; y: number; depth: number } {
		const { rx, ry } = rotateGrid(gx, gy);
		const isoX = (rx - ry) * (TILE_W / 2);
		const isoY = (rx + ry) * (TILE_H / 2);
		return {
			x: width / 2 + camX + isoX * camZoom,
			y: height / 2 + camY + isoY * camZoom,
			depth: rx + ry
		};
	}

	function fitCity() {
		if (!city.blocks.length) return;
		let minSX = Infinity,
			maxSX = -Infinity,
			minSY = Infinity,
			maxSY = -Infinity;
		for (const bl of city.blocks) {
			for (const [gx, gy] of [
				[bl.minX, bl.minY],
				[bl.maxX, bl.minY],
				[bl.maxX, bl.maxY],
				[bl.minX, bl.maxY]
			]) {
				const { rx, ry } = rotateGrid(gx, gy);
				const ix = (rx - ry) * (TILE_W / 2);
				const iy = (rx + ry) * (TILE_H / 2);
				minSX = Math.min(minSX, ix);
				maxSX = Math.max(maxSX, ix);
				minSY = Math.min(minSY, iy);
				maxSY = Math.max(maxSY, iy);
			}
		}
		const spanX = Math.max(120, maxSX - minSX + 140);
		const spanY = Math.max(120, maxSY - minSY + 180);
		const availW = selectedBuilding ? Math.max(320, width - 350) : width;
		const scale = Math.min(1.4, Math.max(0.42, Math.min(availW / spanX, height / spanY) * 0.9));
		camZoom = scale;
		camX = selectedBuilding ? -155 : 0;
		camY = 24;
	}

	function flyToBuilding(b: CityBuilding) {
		selectedId = b.node.id;
		const { rx, ry } = rotateGrid(b.gx, b.gy);
		const ix = (rx - ry) * (TILE_W / 2);
		const iy = (rx + ry) * (TILE_H / 2);
		const targetZoom = Math.max(camZoom, 1.05);
		camZoom = targetZoom;
		camX = -ix * targetZoom - 140;
		camY = -iy * targetZoom + (b.heightPx * targetZoom) * 0.25;
		loadRelatedDocs(b.node.id);
		onNodeClick?.(b.node);
	}

	async function loadRelatedDocs(entityId: string) {
		if (docsCache.has(entityId)) {
			relatedDocs = docsCache.get(entityId)!;
			docsError = '';
			return;
		}
		docsLoading = true;
		docsError = '';
		relatedDocs = [];
		try {
			const res = await get(fetch, `/graph/concepts/${encodeURIComponent(entityId)}/documents`);
			const docs = (res?.documents ?? []) as RelatedDoc[];
			docsCache.set(entityId, docs);
			if (selectedId === entityId) {
				relatedDocs = docs;
			}
		} catch (err: any) {
			if (selectedId === entityId) {
				docsError = err?.message ?? 'Failed to load related documents';
			}
		} finally {
			if (selectedId === entityId) {
				docsLoading = false;
			}
		}
	}

	// Hit-test buildings in reverse painter's order (front-to-back)
	let hitPolys: Array<{ id: string; minX: number; maxX: number; minY: number; maxY: number }> = [];

	let animFrame = 0;
	let plumbobPhase = 0;
	let dashPhase = 0;

	function draw() {
		if (!canvasEl) return;
		const ctx = canvasEl.getContext('2d');
		if (!ctx) return;

		ctx.save();
		ctx.scale(dpr, dpr);

		// Sims-inspired crisp daylight sky/ground backdrop
		const bgGrad = ctx.createLinearGradient(0, 0, 0, height);
		bgGrad.addColorStop(0, '#e8f0f8');
		bgGrad.addColorStop(1, '#dce7f2');
		ctx.fillStyle = bgGrad;
		ctx.fillRect(0, 0, width, height);

		// Subtle isometric grass/city-base grid
		ctx.strokeStyle = 'rgba(148, 163, 184, 0.16)';
		ctx.lineWidth = 1;
		for (let g = -18; g <= 18; g++) {
			const a = gridToScreen(city.cx + g, city.cy - 18);
			const b = gridToScreen(city.cx + g, city.cy + 18);
			ctx.beginPath();
			ctx.moveTo(a.x, a.y);
			ctx.lineTo(b.x, b.y);
			ctx.stroke();

			const c = gridToScreen(city.cx - 18, city.cy + g);
			const d = gridToScreen(city.cx + 18, city.cy + g);
			ctx.beginPath();
			ctx.moveTo(c.x, c.y);
			ctx.lineTo(d.x, d.y);
			ctx.stroke();
		}

		// 1. Draw District Plazas (ground blocks)
		const sortedBlocks = [...city.blocks].sort((a, b) => {
			const da = gridToScreen((a.minX + a.maxX) / 2, (a.minY + a.maxY) / 2).depth;
			const db = gridToScreen((b.minX + b.maxX) / 2, (b.minY + b.maxY) / 2).depth;
			return da - db;
		});

		for (const bl of sortedBlocks) {
			const dimmed = activeDistrict !== 'all' && activeDistrict !== bl.key;
			const rawCorners = [
				gridToScreen(bl.minX, bl.minY),
				gridToScreen(bl.maxX, bl.minY),
				gridToScreen(bl.maxX, bl.maxY),
				gridToScreen(bl.minX, bl.maxY)
			];
			// Identify screen-space corners regardless of 0/90/180/270° rotation
			const pTop = rawCorners.reduce((a, c) => (c.y < a.y ? c : a));
			const pBottom = rawCorners.reduce((a, c) => (c.y > a.y ? c : a));
			const pLeft = rawCorners.reduce((a, c) => (c.x < a.x ? c : a));
			const pRight = rawCorners.reduce((a, c) => (c.x > a.x ? c : a));

			ctx.save();
			ctx.globalAlpha = dimmed ? 0.35 : 1;

			// Raised slab edge (always front-left & front-right in screen space)
			const slabH = 8 * camZoom;
			ctx.fillStyle = '#cbd5e1';
			ctx.beginPath();
			ctx.moveTo(pLeft.x, pLeft.y);
			ctx.lineTo(pBottom.x, pBottom.y);
			ctx.lineTo(pBottom.x, pBottom.y + slabH);
			ctx.lineTo(pLeft.x, pLeft.y + slabH);
			ctx.closePath();
			ctx.fill();

			ctx.fillStyle = '#94a3b8';
			ctx.beginPath();
			ctx.moveTo(pBottom.x, pBottom.y);
			ctx.lineTo(pRight.x, pRight.y);
			ctx.lineTo(pRight.x, pRight.y + slabH);
			ctx.lineTo(pBottom.x, pBottom.y + slabH);
			ctx.closePath();
			ctx.fill();

			// Top plaza surface
			ctx.fillStyle = bl.meta.plaza;
			ctx.strokeStyle = bl.meta.plazaBorder;
			ctx.lineWidth = Math.max(1, 1.5 * camZoom);
			ctx.beginPath();
			ctx.moveTo(pTop.x, pTop.y);
			ctx.lineTo(pRight.x, pRight.y);
			ctx.lineTo(pBottom.x, pBottom.y);
			ctx.lineTo(pLeft.x, pLeft.y);
			ctx.closePath();
			ctx.fill();
			ctx.stroke();

			// District sign label at front-bottom corner
			if (camZoom >= 0.45) {
				ctx.font = `700 ${Math.max(10, Math.round(11 * Math.min(1.15, camZoom)))}px system-ui, sans-serif`;
				ctx.fillStyle = bl.meta.accent;
				ctx.textAlign = 'center';
				ctx.fillText(`${bl.meta.label.toUpperCase()} (${bl.count})`, pBottom.x, pBottom.y + slabH + 13 * camZoom);
			}
			ctx.restore();
		}

		// 2. Optional animated ambient highways between top landmarks
		if (showAllHighways) {
			ctx.save();
			ctx.strokeStyle = 'rgba(99, 102, 241, 0.28)';
			ctx.lineWidth = Math.max(1, 1.3 * camZoom);
			ctx.setLineDash([6, 6]);
			ctx.lineDashOffset = -dashPhase * 0.7;
			const topIds = new Set(city.buildings.slice(0, 20).map((b) => b.node.id));
			const drawn = new Set<string>();
			for (const e of edges) {
				if (!topIds.has(e.source) || !topIds.has(e.target)) continue;
				const k = e.source < e.target ? `${e.source}|${e.target}` : `${e.target}|${e.source}`;
				if (drawn.has(k)) continue;
				drawn.add(k);
				const ba = buildingById.get(e.source);
				const bb = buildingById.get(e.target);
				if (!ba || !bb) continue;
				const sa = gridToScreen(ba.gx, ba.gy);
				const sb = gridToScreen(bb.gx, bb.gy);
				ctx.beginPath();
				ctx.moveTo(sa.x, sa.y);
				ctx.lineTo(sb.x, sb.y);
				ctx.stroke();
			}
			ctx.restore();
		}

		// 3. Draw Buildings back-to-front (Painter's algorithm)
		const sortedBuildings = [...city.buildings].sort((a, b) => {
			const da = gridToScreen(a.gx, a.gy).depth;
			const db = gridToScreen(b.gx, b.gy).depth;
			return da - db;
		});

		const q = searchQuery.trim().toLowerCase();
		const newHits: typeof hitPolys = [];

		for (const b of sortedBuildings) {
			const meta = DISTRICTS[b.district];
			const isSelected = selectedId === b.node.id;
			const isHovered = hoveredId === b.node.id;
			const isNeighbor = focusId ? focusNeighbors.has(b.node.id) : false;
			const matchesSearch = q ? b.node.label.toLowerCase().includes(q) : true;
			const matchesDistrict = activeDistrict === 'all' || activeDistrict === b.district;

			let alpha = 1.0;
			if (!matchesDistrict || !matchesSearch) alpha = 0.2;
			else if (focusId && !isSelected && !isHovered && !isNeighbor) alpha = 0.55;

			const fp = b.footprint * 0.5;
			const center = gridToScreen(b.gx, b.gy);
			const hw = fp * TILE_W * camZoom;
			const hh = fp * TILE_H * camZoom;
			const pN = { x: center.x, y: center.y - hh };
			const pE = { x: center.x + hw, y: center.y };
			const pS = { x: center.x, y: center.y + hh };
			const pW = { x: center.x - hw, y: center.y };
			const h = b.heightPx * camZoom;

			ctx.save();
			ctx.globalAlpha = alpha;

			// Ground shadow
			ctx.fillStyle = 'rgba(15, 23, 42, 0.14)';
			ctx.beginPath();
			ctx.moveTo(pE.x, pE.y);
			ctx.lineTo(pE.x + h * 0.35, pE.y + h * 0.14);
			ctx.lineTo(pS.x + h * 0.35, pS.y + h * 0.14);
			ctx.lineTo(pS.x, pS.y);
			ctx.closePath();
			ctx.fill();

			// Left wall (W -> S)
			ctx.fillStyle = meta.left;
			ctx.beginPath();
			ctx.moveTo(pW.x, pW.y);
			ctx.lineTo(pS.x, pS.y);
			ctx.lineTo(pS.x, pS.y - h);
			ctx.lineTo(pW.x, pW.y - h);
			ctx.closePath();
			ctx.fill();

			// Right wall (S -> E)
			ctx.fillStyle = meta.right;
			ctx.beginPath();
			ctx.moveTo(pS.x, pS.y);
			ctx.lineTo(pE.x, pE.y);
			ctx.lineTo(pE.x, pE.y - h);
			ctx.lineTo(pS.x, pS.y - h);
			ctx.closePath();
			ctx.fill();

			// Floor / window bands when zoomed enough
			if (camZoom >= 0.65 && b.floors >= 2) {
				ctx.strokeStyle = 'rgba(255, 255, 255, 0.22)';
				ctx.lineWidth = Math.max(0.7, 0.9 * camZoom);
				for (let f = 1; f < b.floors; f++) {
					const fy = (f / b.floors) * h;
					ctx.beginPath();
					ctx.moveTo(pW.x + 2, pW.y - fy);
					ctx.lineTo(pS.x - 1, pS.y - fy);
					ctx.lineTo(pE.x - 2, pE.y - fy);
					ctx.stroke();
				}
			}

			// Roof face
			ctx.fillStyle = meta.top;
			ctx.beginPath();
			ctx.moveTo(pN.x, pN.y - h);
			ctx.lineTo(pE.x, pE.y - h);
			ctx.lineTo(pS.x, pS.y - h);
			ctx.lineTo(pW.x, pW.y - h);
			ctx.closePath();
			ctx.fill();

			// Highlight rim
			ctx.strokeStyle = isSelected || isHovered ? '#ffffff' : meta.roofRim;
			ctx.lineWidth = isSelected || isHovered ? Math.max(2, 2.5 * camZoom) : Math.max(0.8, camZoom);
			ctx.stroke();

			// Document count courtyard pips along front edge
			const docPips = Math.min(5, Math.max(1, Math.ceil(Number(b.node.documents ?? 0) / 12)));
			if (camZoom >= 0.7 && Number(b.node.documents ?? 0) > 0) {
				ctx.fillStyle = '#ffffff';
				for (let dp = 0; dp < docPips; dp++) {
					const t = (dp + 1) / (docPips + 1);
					const px = pW.x + (pS.x - pW.x) * t;
					const py = pW.y + (pS.y - pW.y) * t + 3 * camZoom;
					ctx.beginPath();
					ctx.arc(px, py, Math.max(1.5, 2.2 * camZoom), 0, Math.PI * 2);
					ctx.fill();
				}
			}

			// Sims-style floating plumbob over selected building
			if (isSelected) {
				const bob = Math.sin(plumbobPhase) * 4 * camZoom;
				const topCenter = gridToScreen(b.gx, b.gy);
				const py = topCenter.y - h - 22 * camZoom + bob;
				const pw = 7 * camZoom;
				const ph = 12 * camZoom;

				ctx.fillStyle = '#22c55e';
				ctx.beginPath();
				ctx.moveTo(topCenter.x, py - ph);
				ctx.lineTo(topCenter.x + pw, py);
				ctx.lineTo(topCenter.x, py + ph);
				ctx.lineTo(topCenter.x - pw, py);
				ctx.closePath();
				ctx.fill();
				ctx.strokeStyle = '#dcfce7';
				ctx.lineWidth = 1.5;
				ctx.stroke();
			}

			ctx.restore();

			// Record bounding box for fast pointer hit-testing
			newHits.push({
				id: b.node.id,
				minX: Math.min(pN.x, pW.x, pE.x, pS.x),
				maxX: Math.max(pN.x, pW.x, pE.x, pS.x),
				minY: Math.min(pN.y - h, pW.y - h, pE.y - h),
				maxY: pS.y
			});
		}
		hitPolys = newHits;

		// 4. Draw animated glowing transit arcs from focused building to its top neighbors
		if (focusId) {
			const srcB = buildingById.get(focusId);
			const nbrs = (adjacency.get(focusId) ?? []).slice(0, 12);
			if (srcB) {
				const sPt = gridToScreen(srcB.gx, srcB.gy);
				const sy = sPt.y - srcB.heightPx * camZoom;
				const pulseT = (dashPhase * 0.015) % 1;

				for (const nb of nbrs) {
					const dstB = buildingById.get(nb.neighborId);
					if (!dstB) continue;
					const dPt = gridToScreen(dstB.gx, dstB.gy);
					const dy = dPt.y - dstB.heightPx * camZoom;

					const midX = (sPt.x + dPt.x) / 2;
					const midY = Math.min(sy, dy) - 36 * camZoom;
					const lw = Math.max(1.5, Math.min(3.5, 1.5 + nb.count * 0.15));

					ctx.save();
					// Soft under-glow
					ctx.strokeStyle = 'rgba(16, 185, 129, 0.22)';
					ctx.lineWidth = lw + 2.5;
					ctx.beginPath();
					ctx.moveTo(sPt.x, sy);
					ctx.quadraticCurveTo(midX, midY, dPt.x, dy);
					ctx.stroke();

					// Animated flowing dashes
					ctx.strokeStyle = 'rgba(16, 185, 129, 0.92)';
					ctx.lineWidth = lw;
					ctx.setLineDash([8, 6]);
					ctx.lineDashOffset = -dashPhase;
					ctx.beginPath();
					ctx.moveTo(sPt.x, sy);
					ctx.quadraticCurveTo(midX, midY, dPt.x, dy);
					ctx.stroke();

					// Travelling energy pulse along the quadratic Bezier curve
					const omt = 1 - pulseT;
					const px = omt * omt * sPt.x + 2 * omt * pulseT * midX + pulseT * pulseT * dPt.x;
					const py = omt * omt * sy + 2 * omt * pulseT * midY + pulseT * pulseT * dy;
					ctx.setLineDash([]);
					ctx.fillStyle = '#34d399';
					ctx.beginPath();
					ctx.arc(px, py, Math.max(2.5, 3.2 * camZoom), 0, Math.PI * 2);
					ctx.fill();
					ctx.restore();
				}
			}
		}

		// 5. Crisp street-sign labels (only for landmarks when zoomed out, or focused + neighbors, or zoomed in)
		ctx.save();
		ctx.textAlign = 'center';
		for (const b of sortedBuildings) {
			const isSelected = selectedId === b.node.id;
			const isHovered = hoveredId === b.node.id;
			const isNeighbor = focusId ? focusNeighbors.has(b.node.id) : false;
			const isLandmark = b.heightPx >= 72;
			const show =
				isSelected ||
				isHovered ||
				isNeighbor ||
				(q && b.node.label.toLowerCase().includes(q)) ||
				(camZoom >= 1.25 && b.heightPx >= 36) ||
				(camZoom >= 0.72 && isLandmark);

			if (!show) continue;
			const pt = gridToScreen(b.gx, b.gy);
			const ly = pt.y - b.heightPx * camZoom - (isSelected ? 40 : 10) * camZoom;
			const label = b.node.label.length > 26 ? b.node.label.slice(0, 24) + '…' : b.node.label;
			ctx.font = `${isSelected || isHovered ? 700 : 600} 11px system-ui, sans-serif`;
			const tw = ctx.measureText(label).width + 12;

			ctx.fillStyle = isSelected ? '#0f172a' : 'rgba(255, 255, 255, 0.92)';
			ctx.strokeStyle = isSelected ? '#22c55e' : 'rgba(148, 163, 184, 0.55)';
			ctx.lineWidth = 1;
			ctx.beginPath();
			ctx.roundRect(pt.x - tw / 2, ly - 10, tw, 20, 6);
			ctx.fill();
			ctx.stroke();

			ctx.fillStyle = isSelected ? '#ffffff' : '#0f172a';
			ctx.fillText(label, pt.x, ly + 4);
		}
		ctx.restore();

		ctx.restore();
	}

	function tick() {
		plumbobPhase += 0.06;
		dashPhase = (dashPhase + 0.55) % 1000;
		draw();
		if (selectedId || hoveredId || showAllHighways) {
			animFrame = requestAnimationFrame(tick);
		} else {
			animFrame = 0;
		}
	}

	$effect(() => {
		// Trigger redraw whenever state changes
		void city;
		void camX;
		void camY;
		void camZoom;
		void rotation;
		void hoveredId;
		void selectedId;
		void searchQuery;
		void activeDistrict;
		void showAllHighways;
		void width;
		void height;
		draw();
		if ((selectedId || hoveredId || showAllHighways) && !animFrame) {
			animFrame = requestAnimationFrame(tick);
		}
	});

	// Pointer interaction (pan, zoom, click)
	let dragging = false;
	let dragMoved = false;
	let dragStartX = 0;
	let dragStartY = 0;
	let camStartX = 0;
	let camStartY = 0;

	function findHit(clientX: number, clientY: number): string | null {
		if (!canvasEl) return null;
		const rect = canvasEl.getBoundingClientRect();
		const x = clientX - rect.left;
		const y = clientY - rect.top;
		for (let i = hitPolys.length - 1; i >= 0; i--) {
			const h = hitPolys[i];
			if (x >= h.minX && x <= h.maxX && y >= h.minY && y <= h.maxY) {
				return h.id;
			}
		}
		return null;
	}

	function onPointerDown(e: PointerEvent) {
		dragging = true;
		dragMoved = false;
		dragStartX = e.clientX;
		dragStartY = e.clientY;
		camStartX = camX;
		camStartY = camY;
		(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
	}

	function onPointerMove(e: PointerEvent) {
		if (dragging) {
			const dx = e.clientX - dragStartX;
			const dy = e.clientY - dragStartY;
			if (Math.hypot(dx, dy) > 4) dragMoved = true;
			camX = camStartX + dx;
			camY = camStartY + dy;
			return;
		}
		hoveredId = findHit(e.clientX, e.clientY);
	}

	function onPointerUp(e: PointerEvent) {
		const wasClick = !dragMoved;
		dragging = false;
		if (wasClick) {
			const hit = findHit(e.clientX, e.clientY);
			if (hit) {
				selectedId = hit;
				loadRelatedDocs(hit);
				const b = buildingById.get(hit);
				if (b) onNodeClick?.(b.node);
			} else {
				selectedId = null;
				relatedDocs = [];
			}
		}
	}

	function onWheel(e: WheelEvent) {
		e.preventDefault();
		const factor = e.deltaY < 0 ? 1.12 : 0.89;
		const nextZoom = Math.min(2.6, Math.max(0.35, camZoom * factor));
		if (!canvasEl) {
			camZoom = nextZoom;
			return;
		}
		const rect = canvasEl.getBoundingClientRect();
		const mx = e.clientX - rect.left - width / 2;
		const my = e.clientY - rect.top - height / 2;
		const ratio = nextZoom / camZoom;
		camX = mx - (mx - camX) * ratio;
		camY = my - (my - camY) * ratio;
		camZoom = nextZoom;
	}

	onMount(() => {
		const ro = new ResizeObserver((entries) => {
			for (const entry of entries) {
				width = Math.max(320, Math.floor(entry.contentRect.width));
				height = Math.max(480, Math.floor(entry.contentRect.height));
			}
		});
		if (wrapEl) ro.observe(wrapEl);
		setTimeout(fitCity, 30);
		return () => {
			ro.disconnect();
			if (animFrame) cancelAnimationFrame(animFrame);
		};
	});
</script>

<div class="city-wrap" bind:this={wrapEl}>
	<canvas
		bind:this={canvasEl}
		width={Math.round(width * dpr)}
		height={Math.round(height * dpr)}
		style="width: {width}px; height: {height}px; cursor: {hoveredId ? 'pointer' : 'grab'};"
		onpointerdown={onPointerDown}
		onpointermove={onPointerMove}
		onpointerup={onPointerUp}
		onwheel={onWheel}
	></canvas>

	<!-- Top-Left Urban Search & District Filter HUD -->
	<div class="hud-top">
		<div class="search-box">
			<Icon name="search" size={14} />
			<input
				type="text"
				placeholder="Search concept building…"
				bind:value={searchQuery}
			/>
			{#if searchQuery}
				<button class="clear-btn" onclick={() => (searchQuery = '')} title="Clear">×</button>
			{/if}
		</div>
		{#if searchMatches.length > 0}
			<div class="search-dropdown">
				{#each searchMatches as b (b.node.id)}
					<button class="search-item" onclick={() => { flyToBuilding(b); searchQuery = ''; }}>
						<span class="dot" style="background: {DISTRICTS[b.district].accent}"></span>
						<span class="name">{b.node.label}</span>
						<span class="meta">{b.node.documents ?? 0} docs</span>
					</button>
				{/each}
			</div>
		{/if}
		<div class="district-pills">
			<button class="pill" class:on={activeDistrict === 'all'} onclick={() => (activeDistrict = 'all')}>
				All ({city.buildings.length})
			</button>
			{#each city.blocks as bl (bl.key)}
				<button
					class="pill"
					class:on={activeDistrict === bl.key}
					onclick={() => (activeDistrict = activeDistrict === bl.key ? 'all' : bl.key)}
				>
					<span class="dot" style="background: {bl.meta.accent}"></span>
					{bl.meta.label} ({bl.count})
				</button>
			{/each}
		</div>
	</div>

	<!-- Hover Tooltip when no drawer is covering or hovering another building -->
	{#if hoveredBuilding && hoveredBuilding.node.id !== selectedId}
		<div class="hover-card">
			<div class="hover-title">{hoveredBuilding.node.label}</div>
			<div class="hover-meta">
				<span>{DISTRICTS[hoveredBuilding.district].label}</span>
				<span>· {hoveredBuilding.node.documents ?? 0} docs</span>
				<span>· {hoveredBuilding.node.mentions ?? 0} mentions</span>
				<span>· {hoveredBuilding.node.degree ?? 0} links</span>
			</div>
			<div class="hover-hint">Click building to explore documents &amp; links</div>
		</div>
	{/if}

	<!-- Bottom-Left Camera Controls -->
	<div class="hud-controls">
		<button class="ctrl-btn" onclick={() => (camZoom = Math.min(2.6, camZoom * 1.2))} title="Zoom in">+</button>
		<button class="ctrl-btn" onclick={() => (camZoom = Math.max(0.35, camZoom * 0.82))} title="Zoom out">−</button>
		<button class="ctrl-btn" onclick={() => { rotation = ((rotation + 1) % 4) as 0 | 1 | 2 | 3; }} title="Rotate city 90°">↻ 90°</button>
		<button class="ctrl-btn" onclick={fitCity} title="Fit entire city">Fit</button>
		<button
			class="ctrl-btn"
			class:active={showAllHighways}
			onclick={() => (showAllHighways = !showAllHighways)}
			title="Toggle background concept roads"
		>
			Roads
		</button>
	</div>

	<!-- Right City Inspector Drawer: Concept + Related Documents -->
	{#if selectedBuilding}
		{@const b = selectedBuilding}
		{@const dMeta = DISTRICTS[b.district]}
		{@const nbrs = (adjacency.get(b.node.id) ?? []).slice(0, 18)}
		<aside class="inspector">
			<div class="insp-head">
				<div>
					<span class="insp-badge" style="background: {dMeta.plaza}; color: {dMeta.accent}; border-color: {dMeta.plazaBorder}">
						{dMeta.label}
					</span>
					<h3>{b.node.label}</h3>
				</div>
				<button class="close-btn" onclick={() => (selectedId = null)} title="Close">×</button>
			</div>

			<div class="kpis">
				<div class="kpi"><strong>{b.node.documents ?? 0}</strong><span>Documents</span></div>
				<div class="kpi"><strong>{b.node.mentions ?? 0}</strong><span>Mentions</span></div>
				<div class="kpi"><strong>{b.node.degree ?? 0}</strong><span>Links</span></div>
			</div>

			<div class="insp-section">
				<h4>Related Documents ({relatedDocs.length})</h4>
				{#if docsLoading}
					<p class="muted">Loading documents…</p>
				{:else if docsError}
					<p class="muted">{docsError}</p>
				{:else if relatedDocs.length === 0}
					<p class="muted">No library documents linked yet.</p>
				{:else}
					<div class="doc-list">
						{#each relatedDocs as doc (doc.id)}
							<a class="doc-card" href={`/admin/${doc.id}`}>
								<div class="doc-title">{doc.title}</div>
								<div class="doc-meta">
									<span>{doc.mentions} mentions</span>
									{#if doc.folder_path}
										<span>· {doc.folder_path}</span>
									{/if}
								</div>
							</a>
						{/each}
					</div>
				{/if}
			</div>

			<div class="insp-section">
				<h4>Connected Buildings ({nbrs.length})</h4>
				<div class="nbr-list">
					{#each nbrs as nb (nb.neighborId)}
						{@const nbB = buildingById.get(nb.neighborId)}
						{#if nbB}
							<button class="nbr-chip" onclick={() => flyToBuilding(nbB)}>
								<span class="dot" style="background: {DISTRICTS[nbB.district].accent}"></span>
								<span class="nbr-name">{nbB.node.label}</span>
								<span class="nbr-rel">{nb.rels[0]} ({nb.count})</span>
							</button>
						{/if}
					{/each}
				</div>
			</div>
		</aside>
	{/if}
</div>

<style>
	.city-wrap {
		position: relative;
		width: 100%;
		height: 640px;
		min-height: 520px;
		border-radius: 14px;
		overflow: hidden;
		border: 1px solid #cbd5e1;
		background: #e8f0f8;
		user-select: none;
	}
	.hud-top {
		position: absolute;
		top: 12px;
		left: 12px;
		right: 340px;
		display: flex;
		flex-direction: column;
		gap: 8px;
		pointer-events: none;
		z-index: 4;
	}
	.search-box {
		pointer-events: auto;
		display: inline-flex;
		align-items: center;
		gap: 6px;
		width: 260px;
		background: rgba(255, 255, 255, 0.94);
		border: 1px solid #cbd5e1;
		border-radius: 9px;
		padding: 6px 10px;
		box-shadow: 0 4px 14px rgba(15, 23, 42, 0.08);
	}
	.search-box input {
		border: 0;
		outline: 0;
		background: transparent;
		font-size: 13px;
		width: 100%;
		color: #0f172a;
	}
	.clear-btn {
		border: 0;
		background: transparent;
		font-size: 16px;
		cursor: pointer;
		color: #64748b;
	}
	.search-dropdown {
		pointer-events: auto;
		width: 280px;
		background: #fff;
		border: 1px solid #cbd5e1;
		border-radius: 10px;
		box-shadow: 0 10px 24px rgba(15, 23, 42, 0.14);
		overflow: hidden;
	}
	.search-item {
		width: 100%;
		display: flex;
		align-items: center;
		gap: 8px;
		padding: 8px 10px;
		border: 0;
		background: #fff;
		text-align: left;
		cursor: pointer;
		font-size: 12px;
	}
	.search-item:hover { background: #f1f5f9; }
	.search-item .name { flex: 1; font-weight: 600; color: #0f172a; }
	.search-item .meta { color: #64748b; }

	.district-pills {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
		pointer-events: auto;
	}
	.pill {
		display: inline-flex;
		align-items: center;
		gap: 5px;
		padding: 4px 10px;
		border-radius: 999px;
		border: 1px solid #cbd5e1;
		background: rgba(255, 255, 255, 0.9);
		font-size: 11.5px;
		font-weight: 600;
		color: #334155;
		cursor: pointer;
	}
	.pill.on {
		background: #0f172a;
		color: #fff;
		border-color: #0f172a;
	}
	.dot {
		width: 8px;
		height: 8px;
		border-radius: 999px;
		flex-shrink: 0;
	}

	.hover-card {
		position: absolute;
		bottom: 58px;
		left: 12px;
		background: rgba(15, 23, 42, 0.92);
		color: #f8fafc;
		padding: 9px 12px;
		border-radius: 10px;
		font-size: 12px;
		pointer-events: none;
		z-index: 4;
		max-width: 320px;
	}
	.hover-title { font-weight: 700; font-size: 13px; margin-bottom: 2px; }
	.hover-meta { color: #cbd5e1; display: flex; gap: 6px; flex-wrap: wrap; }
	.hover-hint { color: #86efac; font-size: 11px; margin-top: 4px; }

	.hud-controls {
		position: absolute;
		bottom: 12px;
		left: 12px;
		display: flex;
		gap: 6px;
		z-index: 4;
	}
	.ctrl-btn {
		padding: 6px 11px;
		border-radius: 8px;
		border: 1px solid #cbd5e1;
		background: rgba(255, 255, 255, 0.94);
		color: #0f172a;
		font-size: 12px;
		font-weight: 600;
		cursor: pointer;
		box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08);
	}
	.ctrl-btn.active {
		background: #0f172a;
		color: #fff;
		border-color: #0f172a;
	}

	.inspector {
		position: absolute;
		top: 12px;
		right: 12px;
		bottom: 12px;
		width: 320px;
		background: rgba(255, 255, 255, 0.97);
		border: 1px solid #cbd5e1;
		border-radius: 12px;
		box-shadow: 0 12px 30px rgba(15, 23, 42, 0.14);
		padding: 14px;
		display: flex;
		flex-direction: column;
		gap: 12px;
		overflow-y: auto;
		z-index: 5;
	}
	.insp-head {
		display: flex;
		justify-content: space-between;
		align-items: flex-start;
		gap: 8px;
	}
	.insp-head h3 {
		margin: 6px 0 0;
		font-size: 16px;
		line-height: 1.25;
		color: #0f172a;
		text-transform: capitalize;
	}
	.insp-badge {
		display: inline-block;
		font-size: 11px;
		font-weight: 700;
		padding: 2px 8px;
		border-radius: 999px;
		border: 1px solid;
	}
	.close-btn {
		border: 0;
		background: #f1f5f9;
		width: 26px;
		height: 26px;
		border-radius: 999px;
		font-size: 16px;
		cursor: pointer;
		color: #475569;
		flex-shrink: 0;
	}
	.kpis {
		display: grid;
		grid-template-columns: repeat(3, 1fr);
		gap: 8px;
	}
	.kpi {
		background: #f8fafc;
		border: 1px solid #e2e8f0;
		border-radius: 8px;
		padding: 7px 8px;
		text-align: center;
	}
	.kpi strong { display: block; font-size: 15px; color: #0f172a; }
	.kpi span { font-size: 11px; color: #64748b; }

	.insp-section h4 {
		margin: 0 0 8px;
		font-size: 12px;
		text-transform: uppercase;
		letter-spacing: 0.04em;
		color: #475569;
	}
	.muted { font-size: 12px; color: #64748b; margin: 0; }
	.doc-list {
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.doc-card {
		display: block;
		padding: 8px 10px;
		border-radius: 8px;
		border: 1px solid #e2e8f0;
		background: #f8fafc;
		text-decoration: none;
		color: inherit;
	}
	.doc-card:hover {
		border-color: #6366f1;
		background: #eef2ff;
	}
	.doc-title {
		font-size: 12.5px;
		font-weight: 600;
		color: #0f172a;
		line-height: 1.3;
	}
	.doc-meta {
		font-size: 11px;
		color: #64748b;
		margin-top: 3px;
	}

	.nbr-list {
		display: flex;
		flex-direction: column;
		gap: 5px;
	}
	.nbr-chip {
		display: flex;
		align-items: center;
		gap: 7px;
		width: 100%;
		padding: 6px 8px;
		border-radius: 8px;
		border: 1px solid #e2e8f0;
		background: #fff;
		cursor: pointer;
		text-align: left;
		font-size: 12px;
	}
	.nbr-chip:hover { background: #f1f5f9; border-color: #94a3b8; }
	.nbr-name { flex: 1; font-weight: 600; color: #0f172a; text-transform: capitalize; }
	.nbr-rel { font-size: 10.5px; color: #64748b; }
</style>
