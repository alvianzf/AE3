<script lang="ts">
	let {
		images = $bindable<string[]>([]),
		disabled = false
	}: { images?: string[]; disabled?: boolean } = $props();

	function remove(idx: number) {
		images = images.filter((_, i) => i !== idx);
	}
</script>

{#if images.length > 0}
	<div class="img-strip" aria-label="Attached images">
		{#each images as src, idx (idx)}
			<div class="img-thumb">
				<img {src} alt="Attached screenshot {idx + 1}" />
				{#if !disabled}
					<button type="button" class="img-rm" onclick={() => remove(idx)} aria-label="Remove image {idx + 1}">&times;</button>
				{/if}
			</div>
		{/each}
	</div>
{/if}

<style>
	.img-strip {
		display: flex; flex-wrap: wrap; gap: .45rem; padding: .2rem 0;
	}
	.img-thumb {
		position: relative; width: 52px; height: 52px; border-radius: 8px;
		border: 1px solid var(--line-2); overflow: hidden; background: var(--panel-2); flex-shrink: 0;
	}
	.img-thumb img {
		width: 100%; height: 100%; object-fit: cover; display: block;
	}
	.img-rm {
		position: absolute; top: 2px; right: 2px; width: 16px; height: 16px; border-radius: 50%;
		border: none; background: rgba(15, 23, 42, .75); color: #fff; font-size: 11px; line-height: 1;
		display: grid; place-items: center; cursor: pointer; padding: 0;
	}
	.img-rm:hover { background: var(--danger); }
</style>
