<script lang="ts">
	import { renderAnswerHtml } from '$lib/markdown';
	import Icon from '$lib/components/Icon.svelte';
	import ImagePreviewStrip from '$lib/components/ImagePreviewStrip.svelte';
	import { extractPastedImages, readImageFiles } from '$lib/imagePaste';
	import { askLibrary, AGENT_LABELS, EXAMPLES } from '$lib/stores/askLibrary.svelte';

	let scrollEl: HTMLDivElement | undefined = $state();
	let fileEl: HTMLInputElement | undefined = $state();

	async function onPaste(e: ClipboardEvent) {
		const added = await extractPastedImages(e, askLibrary.images.length);
		if (added.length) askLibrary.addImages(added);
	}

	async function onPickFiles(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const added = await readImageFiles(input.files, askLibrary.images.length);
		if (added.length) askLibrary.addImages(added);
		input.value = '';
	}

	$effect(() => {
		void askLibrary.turns.length;
		void askLibrary.streamingAnswer;
		void askLibrary.streamingThinking;
		if (askLibrary.expanded && scrollEl) {
			const el = scrollEl;
			requestAnimationFrame(() => { el.scrollTop = el.scrollHeight; });
		}
	});

	function submit(e: Event) {
		askLibrary.ask(e);
	}

	function onAnswerClick(e: MouseEvent, t: any) {
		const btn = (e.target as HTMLElement).closest('.cite') as HTMLElement | null;
		if (!btn) return;
		const s = (t.sources ?? []).find((src: any) => src.label === btn.dataset.cite);
		if (s?.kind === 'chunk' && s.document_id) {
			const url = `/practitioner/knowledge/${s.document_id}?locator=${encodeURIComponent(s.locator ?? '')}`;
			window.open(url, '_blank', 'noopener');
		}
	}

	function formatTime(iso: string): string {
		if (!iso) return '';
		try {
			const d = new Date(iso);
			return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
		} catch {
			return '';
		}
	}
</script>

{#if askLibrary.expanded}
	<div class="al-overlay" role="presentation" onclick={(e) => { if (e.target === e.currentTarget) askLibrary.close(); }}>
		<div class="al-shell">
			<aside class="al-sidebar">
				<div class="al-side-top">
					<button type="button" class="al-new-btn" onclick={() => askLibrary.startFresh()} disabled={askLibrary.asking}>
						<Icon name="plus" size={14} />
						<span>New search</span>
					</button>
				</div>
				<div class="al-side-label">History</div>
				<div class="al-threads">
					{#if !askLibrary.threads.length}
						<p class="al-side-empty">No past searches yet.</p>
					{:else}
						{#each askLibrary.threads as th (th.thread_id)}
							<div
								class="al-thread-item"
								class:active={askLibrary.activeThreadId === th.thread_id}
							>
								<button
									type="button"
									class="al-thread-btn"
									onclick={() => askLibrary.selectThread(th.thread_id)}
									disabled={askLibrary.asking}
									title={th.title}
								>
									<span class="al-thread-title">{th.title}</span>
									<span class="al-thread-meta">
										{th.turn_count} {th.turn_count === 1 ? 'turn' : 'turns'}
										{#if th.updated_at} · {formatTime(th.updated_at)}{/if}
									</span>
								</button>
								<button
									type="button"
									class="al-thread-del"
									onclick={(e) => askLibrary.deleteThread(th.thread_id, e)}
									title="Delete conversation"
									aria-label="Delete conversation"
								>
									<Icon name="trash" size={12} />
								</button>
							</div>
						{/each}
					{/if}
				</div>
			</aside>

			<div class="al-main">
				<div class="al-modal-head">
					<span class="al-ico"><Icon name="book" size={18} /></span>
					<div>
						<h2>Ask the Library</h2>
						<p>General clinical reference search — no client data</p>
					</div>
					<button type="button" class="al-close" onclick={() => askLibrary.close()} aria-label="Close">
						<Icon name="x" size={16} />
					</button>
				</div>

				<div class="al-thread" bind:this={scrollEl}>
					{#if askLibrary.loadingThread}
						<p class="hint empty-text">Loading conversation…</p>
					{:else if !askLibrary.turns.length && !askLibrary.streamingAnswer && !askLibrary.asking}
						<div class="al-empty-state">
							<div class="al-empty-ico"><Icon name="book" size={24} /></div>
							<h3>Start a fresh library search</h3>
							<p class="hint">Ask about protocols, mechanisms, lab markers, or specific authors (e.g. &ldquo;find all sources from Sara G&rdquo;).</p>
							<div class="al-examples">
								{#each EXAMPLES as ex}
									<button type="button" class="al-ex-chip" onclick={() => askLibrary.useExample(ex)}>{ex}</button>
								{/each}
							</div>
						</div>
					{/if}

					{#each askLibrary.turns as t (t.id)}
						<div class="al-turn">
							<div class="al-q-bubble">{t.question}</div>
							<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
							<div class="al-turn-a" onclick={(e) => onAnswerClick(e, t)}>
								{@html renderAnswerHtml(t.answer, new Map((t.sources ?? []).map((s: any) => [s.label, s.title])))}
							</div>
							{#if t.sources?.length || t.searched?.length}
								<div class="al-turn-footer">
									{#if t.sources?.length}
										<span class="al-badge">{t.sources.length} cited source{t.sources.length === 1 ? '' : 's'}</span>
									{/if}
									{#if t.searched?.length}
										<span class="al-turn-meta">{t.searched.length} source{t.searched.length === 1 ? '' : 's'} searched</span>
									{/if}
									{#if t.total_time_s}
										<span class="al-turn-meta">· {t.total_time_s}s</span>
									{/if}
								</div>
							{/if}
						</div>
					{/each}

					{#if askLibrary.asking}
						<div class="al-turn">
							<div class="al-steps">
								{#each askLibrary.steps as s}
									<div class="step" class:done={s.status === 'done'} class:error={s.status === 'error'}>
										{#if s.status === 'running'}<span class="spin" aria-hidden="true"></span>{:else}<span class="dot" aria-hidden="true"></span>{/if}
										{AGENT_LABELS[s.agent] ?? s.agent}
										{#if s.progress}<span class="hint">{s.progress}</span>{/if}
									</div>
								{/each}
							</div>
							{#if askLibrary.streamingThinking && !askLibrary.streamingAnswer}
								<div class="al-thinking">
									<div class="thinking-label">
										<span class="spin" aria-hidden="true"></span>
										Thinking (unverified, not the final answer)
									</div>
									<div class="thinking-text">{askLibrary.streamingThinking}</div>
								</div>
							{/if}
							{#if askLibrary.streamingAnswer}
								<div class="al-turn-a">{@html renderAnswerHtml(askLibrary.streamingAnswer)}</div>
							{/if}
						</div>
					{/if}
				</div>

				<form class="al-composer al-modal-composer" onsubmit={submit}>
					<ImagePreviewStrip bind:images={askLibrary.images} disabled={askLibrary.asking} />
					<textarea
						rows="2"
						placeholder="Ask the knowledge library or paste an image (Ctrl/⌘+V)…"
						bind:value={askLibrary.question}
						disabled={askLibrary.asking}
						onpaste={onPaste}
						onkeydown={(e) => {
							if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(e); }
						}}
					></textarea>
					<div class="al-composer-row">
						<div class="al-composer-left">
							<div class="al-mode-toggle">
								<button type="button" class:on={askLibrary.retrievalMode === 'general_lookup'} disabled={askLibrary.asking}
									onclick={() => (askLibrary.retrievalMode = 'general_lookup')}>General lookup</button>
								<button type="button" class:on={askLibrary.retrievalMode === 'deep_research'} disabled={askLibrary.asking}
									onclick={() => (askLibrary.retrievalMode = 'deep_research')}>Deep research</button>
							</div>
							<input bind:this={fileEl} type="file" accept="image/*" multiple hidden onchange={onPickFiles} />
							<button type="button" class="al-attach-btn" disabled={askLibrary.asking || askLibrary.images.length >= 4}
								onclick={() => fileEl?.click()} title="Attach or paste image">
								<Icon name="upload" size={13} /> Image
							</button>
						</div>
						<button type="submit" class="al-send" disabled={askLibrary.asking || (!askLibrary.question.trim() && askLibrary.images.length === 0)}>
							<Icon name="chevron" size={14} />Ask
						</button>
					</div>
				</form>
			</div>
		</div>
	</div>
{/if}

<style>
	.al-overlay {
		position: fixed; inset: 0; background: rgba(15, 22, 18, .48); backdrop-filter: blur(4px);
		z-index: 60; display: grid; place-items: center; padding: var(--space-5);
	}
	.al-shell {
		width: min(980px, 100%); height: min(84vh, 760px); background: var(--panel); border: 1px solid var(--line);
		border-radius: 16px; display: grid; grid-template-columns: 245px minmax(0, 1fr);
		box-shadow: var(--shadow); overflow: hidden;
	}
	.al-sidebar {
		background: var(--panel-2); border-right: 1px solid var(--line);
		display: flex; flex-direction: column; min-height: 0;
	}
	.al-side-top { padding: var(--space-3); border-bottom: 1px solid var(--line); }
	.al-new-btn {
		width: 100%; display: inline-flex; align-items: center; justify-content: center; gap: .45rem;
		padding: .5rem .75rem; border-radius: 10px; border: 1px solid var(--line);
		background: var(--panel); color: var(--ink); font: inherit; font-size: var(--text-xs);
		font-weight: 650; cursor: pointer; transition: border-color .15s var(--ease);
	}
	.al-new-btn:hover { border-color: var(--accent); color: var(--accent-ink); }
	.al-side-label {
		padding: .65rem var(--space-3) .35rem; font-size: 11px; font-weight: 700;
		text-transform: uppercase; letter-spacing: .06em; color: var(--muted);
	}
	.al-threads { flex: 1 1 auto; overflow-y: auto; padding: 0 var(--space-2) var(--space-3); display: flex; flex-direction: column; gap: 2px; }
	.al-side-empty { font-size: var(--text-xs); color: var(--muted); padding: .5rem .6rem; margin: 0; }
	.al-thread-item {
		display: flex; align-items: center; gap: 4px; border-radius: 9px; padding: 2px 4px 2px 2px;
		transition: background .12s var(--ease);
	}
	.al-thread-item:hover { background: color-mix(in srgb, var(--panel) 75%, transparent); }
	.al-thread-item.active { background: var(--accent-soft); }
	.al-thread-btn {
		flex: 1 1 auto; min-width: 0; text-align: left; border: none; background: none;
		padding: .42rem .5rem; cursor: pointer; display: flex; flex-direction: column; gap: 2px; color: inherit;
	}
	.al-thread-title {
		font-size: var(--text-xs); font-weight: 600; color: var(--ink);
		white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
	}
	.al-thread-item.active .al-thread-title { color: var(--accent-ink); }
	.al-thread-meta { font-size: 10.5px; color: var(--muted); }
	.al-thread-del {
		border: none; background: none; color: var(--muted); cursor: pointer; padding: .35rem;
		border-radius: 6px; opacity: 0; transition: opacity .12s, color .12s;
	}
	.al-thread-item:hover .al-thread-del { opacity: 1; }
	.al-thread-del:hover { color: var(--danger); }

	.al-main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
	.al-modal-head {
		display: flex; align-items: center; gap: .75rem; padding: var(--space-3) var(--space-5);
		border-bottom: 1px solid var(--line); flex: 0 0 auto;
	}
	.al-ico {
		width: 2.1rem; height: 2.1rem; border-radius: 10px; display: grid; place-items: center;
		background: var(--accent-soft); color: var(--accent-ink); flex: 0 0 auto;
	}
	.al-modal-head h2 { font-size: 1rem; font-weight: 700; color: var(--ink); letter-spacing: -.01em; margin: 0; }
	.al-modal-head p { font-size: var(--text-xs); color: var(--muted); margin: .1rem 0 0; }
	.al-modal-head > div { flex: 1 1 auto; }
	.al-close {
		border: none; background: none; color: var(--muted); cursor: pointer; padding: .4rem;
		border-radius: 8px; flex: 0 0 auto;
	}
	.al-close:hover { background: var(--panel-2); color: var(--ink); }

	.al-thread { flex: 1 1 auto; overflow-y: auto; padding: var(--space-5); display: flex; flex-direction: column; gap: var(--space-5); }
	.al-empty-state {
		margin: auto; max-width: 500px; text-align: center; display: flex; flex-direction: column;
		align-items: center; gap: var(--space-3); padding: var(--space-5) 0;
	}
	.al-empty-ico {
		width: 3rem; height: 3rem; border-radius: 14px; display: grid; place-items: center;
		background: var(--accent-soft); color: var(--accent-ink);
	}
	.al-empty-state h3 { margin: 0; font-size: 1.05rem; font-weight: 700; color: var(--ink); }
	.al-examples { display: flex; flex-wrap: wrap; justify-content: center; gap: .45rem; margin-top: .25rem; }
	.al-ex-chip {
		border: 1px solid var(--line); background: var(--panel-2); color: var(--ink-2);
		border-radius: 999px; padding: .35rem .75rem; font-size: var(--text-xs); cursor: pointer;
	}
	.al-ex-chip:hover { border-color: var(--accent); color: var(--ink); }

	.al-turn { display: flex; flex-direction: column; gap: .6rem; }
	.al-q-bubble {
		align-self: flex-end; max-width: 82%; background: var(--panel-2); border: 1px solid var(--line);
		border-radius: 12px 12px 4px 12px; padding: .55rem .85rem;
		font-weight: 600; font-size: var(--text-sm); color: var(--ink);
	}
	.al-turn-a { font-size: var(--text-sm); color: var(--ink); line-height: 1.6; }
	.al-turn-footer { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; }
	.al-badge {
		font-size: 11px; font-weight: 650; color: var(--accent-ink); background: var(--accent-soft);
		padding: 2px 8px; border-radius: 999px; white-space: nowrap; flex-shrink: 0;
	}
	.al-turn-meta { font-size: var(--text-xs); color: var(--muted); }
	.empty-text { text-align: center; padding: var(--space-5) 0; }

	.al-composer { display: flex; flex-direction: column; gap: .5rem; }
	.al-composer textarea {
		width: 100%; resize: vertical; min-height: 2.6rem; border: 1px solid var(--line); border-radius: 10px;
		background: var(--panel); color: var(--ink); padding: .55rem .7rem; font: inherit; font-size: var(--text-sm);
	}
	.al-composer textarea:focus { outline: none; border-color: var(--accent); }
	.al-composer-row { display: flex; align-items: center; justify-content: space-between; gap: .5rem; flex-wrap: wrap; }
	.al-composer-left { display: flex; align-items: center; gap: .45rem; flex-wrap: wrap; }
	.al-attach-btn {
		display: inline-flex; align-items: center; gap: .3rem; border: 1px solid var(--line);
		background: var(--panel-2); color: var(--ink-2); border-radius: 8px; padding: .28rem .55rem;
		font-size: var(--text-xs); font-weight: 600; cursor: pointer; white-space: nowrap; flex-shrink: 0;
	}
	.al-attach-btn:hover:not(:disabled) { border-color: var(--accent); color: var(--ink); }
	.al-attach-btn:disabled { opacity: .45; cursor: not-allowed; }
	.al-mode-toggle {
		display: inline-flex; background: var(--panel-2); border: 1px solid var(--line); border-radius: 8px; padding: 2px; gap: 2px;
	}
	.al-mode-toggle button {
		border: none; background: none; padding: .28rem .6rem; border-radius: 6px; font-size: var(--text-xs);
		color: var(--muted); cursor: pointer; font-weight: 600;
	}
	.al-mode-toggle button.on { background: var(--panel); color: var(--ink); box-shadow: 0 1px 2px rgba(0,0,0,.06); }
	.al-send {
		display: inline-flex; align-items: center; gap: .35rem; background: var(--accent); color: var(--accent-on, #fff);
		border: none; border-radius: 9px; padding: .42rem .9rem; font-size: var(--text-xs); font-weight: 650; cursor: pointer;
	}
	.al-send:disabled { opacity: .45; cursor: not-allowed; }
	.al-modal-composer { padding: var(--space-3) var(--space-5) var(--space-4); border-top: 1px solid var(--line); flex: 0 0 auto; }

	.al-steps { display: flex; flex-direction: column; gap: .25rem; }
	.step { display: flex; align-items: center; gap: .5rem; font-size: var(--text-xs); color: var(--muted); }
	.step.done { color: var(--ink-2); }
	.step.error { color: var(--danger); }
	.dot { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); }
	.spin { width: 10px; height: 10px; border-radius: 50%; border: 1.5px solid var(--line); border-top-color: var(--accent); animation: al-spin .7s linear infinite; }
	@keyframes al-spin { to { transform: rotate(360deg); } }

	.al-thinking {
		border: 1px dashed var(--line); border-radius: 10px; padding: .6rem .75rem; background: var(--panel-2);
	}
	.thinking-label { display: flex; align-items: center; gap: .4rem; font-size: var(--text-xs); color: var(--muted); font-weight: 600; }
	.thinking-text { font-size: var(--text-xs); color: var(--muted); white-space: pre-wrap; margin-top: .35rem; max-height: 9rem; overflow-y: auto; }

	:global(.al-turn-a .cite) {
		background: none; border: none; padding: 0 2px; color: var(--accent-ink); font-weight: 700; cursor: pointer;
	}

	@media (max-width: 720px) {
		.al-shell { grid-template-columns: 1fr; height: 90vh; }
		.al-sidebar { display: none; }
	}
</style>
