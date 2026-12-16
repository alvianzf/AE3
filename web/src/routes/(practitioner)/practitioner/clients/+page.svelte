<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { goto, invalidateAll } from '$app/navigation';
	import { post, del } from '$lib/api';
	import { toast } from '$lib/stores/toast';
	import DataTable from '$lib/components/DataTable.svelte';
	import Button from '$lib/components/Button.svelte';
	import Dialog from '$lib/components/Dialog.svelte';
	import TextField from '$lib/components/TextField.svelte';
	import Icon from '$lib/components/Icon.svelte';

	let { data } = $props();
	let open = $state(false);
	let name = $state('');
	let email = $state('');
	let dob = $state('');
	let country = $state('');
	let submitting = $state(false);

	// specs/v4.1/03 H5 — arriving from "Add as client" on the Contacts page
	// (?prefill_name=&prefill_email=) opens this dialog pre-filled instead
	// of requiring the name/email to be retyped.
	let triageFilter = $state<'all' | 'flagged' | 'intake' | 'drafts'>('all');
	const allClients = $derived(data.clients ?? []);
	const flaggedTotal = $derived(allClients.filter((c: any) => (c.flagged_count ?? 0) > 0).length);
	const intakeTotal = $derived(allClients.filter((c: any) => c.has_unviewed_intake).length);
	const draftTotal = $derived(allClients.filter((c: any) => (c.draft_report_count ?? 0) > 0).length);
	const displayedClients = $derived.by(() => {
		if (triageFilter === 'flagged') return allClients.filter((c: any) => (c.flagged_count ?? 0) > 0);
		if (triageFilter === 'intake') return allClients.filter((c: any) => c.has_unviewed_intake);
		if (triageFilter === 'drafts') return allClients.filter((c: any) => (c.draft_report_count ?? 0) > 0);
		return allClients;
	});

	onMount(() => {
		const prefillName = page.url.searchParams.get('prefill_name');
		const prefillEmail = page.url.searchParams.get('prefill_email');
		const openNew = page.url.searchParams.get('new');
		const filterParam = page.url.searchParams.get('filter');
		if (filterParam === 'intake') {
			triageFilter = 'intake';
		} else if (filterParam === 'flagged') {
			triageFilter = 'flagged';
		}
		if (openNew === '1' || prefillName || prefillEmail) {
			name = prefillName ?? '';
			email = prefillEmail ?? '';
			open = true;
			goto('/practitioner/clients', { replaceState: true, noScroll: true, keepFocus: true });
		}
	});

	let removeOpen = $state(false);
	let removeTarget = $state<{ id: string; name: string } | null>(null);
	let removing = $state(false);

	async function create(e: Event, goConsult = false) {
		e.preventDefault();
		submitting = true;
		try {
			const created = await post(fetch, '/me/clients', { name, email, dob: dob || null, country: country || null });
			toast('Client added.');
			open = false;
			name = email = dob = country = '';
			if (goConsult && created?.id) {
				await goto(`/practitioner/consult?client=${created.id}`);
				return;
			}
			await invalidateAll();
		} catch (err: any) {
			toast(err.message, 'alert');
		} finally {
			submitting = false;
		}
	}

	// specs/v4.1/03 M9 — was a native confirm(), the only destructive action
	// in this portal not using the app's own Dialog component.
	async function confirmRemove() {
		if (!removeTarget) return;
		removing = true;
		try {
			await del(fetch, `/me/clients/${removeTarget.id}`);
			toast('Client removed.');
			removeOpen = false;
			removeTarget = null;
			await invalidateAll();
		} catch (err: any) {
			toast(err.message, 'alert');
		} finally {
			removing = false;
		}
	}
</script>

<svelte:head><title>Clients — Practitioner portal</title></svelte:head>

<div class="pane-row"><div class="detail-pane"><div class="detail-head"><div class="head-title"><span class="head-ico"><Icon name="users" size={16} /></span><h1>Clients</h1></div><div class="head-actions">{@render actions()}</div></div>
	{#snippet actions()}
		<Button variant="filled" onclick={() => (open = true)}><Icon name="plus" size={15} />Add client</Button>
	{/snippet}
	<div class="triage-bar">
		<button type="button" class:on={triageFilter === 'all'} onclick={() => (triageFilter = 'all')}>All ({allClients.length})</button>
		<button type="button" class:on={triageFilter === 'flagged'} class:warn={flaggedTotal > 0} onclick={() => (triageFilter = 'flagged')}>Flagged Labs ({flaggedTotal})</button>
		<button type="button" class:on={triageFilter === 'intake'} onclick={() => (triageFilter = 'intake')}>New Intake ({intakeTotal})</button>
		<button type="button" class:on={triageFilter === 'drafts'} onclick={() => (triageFilter = 'drafts')}>Draft Reports ({draftTotal})</button>
	</div>
	<DataTable
		columns={[
			{ key: 'name', label: 'Client', sortable: true },
			{ key: 'flagged_count', label: 'Flagged', sortable: true },
			{ key: 'files_count', label: 'Clinical Status' },
			{ key: 'last_session_at', label: 'Last Consult', sortable: true },
			{ key: 'actions', label: '' }
		]}
		rows={displayedClients}
		empty={triageFilter === 'all' ? 'No clients yet — add your first one.' : 'No clients match this triage filter.'}
	>
		{#snippet row(c)}
			<td>
				<div class="client-cell">
					<a class="client-name" href="/practitioner/clients/{c.id}">{c.name}</a>
					{#if c.has_unviewed_intake}<span class="triage-pill triage-intake">New intake</span>{/if}
					<div class="client-sub">{c.email}{#if c.country} · {c.country}{/if}</div>
				</div>
			</td>
			<td>
				{#if Number(c.flagged_count ?? 0) > 0}
					<a class="triage-pill triage-flag" href="/practitioner/clients/{c.id}">{c.flagged_count} flagged</a>
				{:else}
					<span class="triage-muted">0</span>
				{/if}
			</td>
			<td>
				<div class="status-pills">
					{#if Number(c.draft_report_count ?? 0) > 0}
						<span class="triage-pill triage-draft">{c.draft_report_count} draft report</span>
					{/if}
					<span class="triage-muted">{c.files_count ?? 0} files · {c.sessions ?? 0} consults</span>
				</div>
			</td>
			<td>{(c.last_session_at as string | null)?.slice(0, 10) ?? 'Never'}</td>
			<td class="row-actions">
				<Button variant="outlined" href="/practitioner/consult?client={c.id}"><Icon name="message" size={14} />Consult</Button>
				<Button variant="text" onclick={() => { removeTarget = { id: c.id as string, name: c.name as string }; removeOpen = true; }}><Icon name="trash" size={15} />Remove</Button>
			</td>
		{/snippet}
	</DataTable>
</div></div>

<Dialog bind:open title="Add a client">
	<form onsubmit={(e) => create(e, false)} id="add-client-form">
		<TextField label="Name" bind:value={name} required />
		<TextField label="Email" type="email" bind:value={email} required />
		<TextField label="Date of birth" type="date" bind:value={dob} />
		<TextField label="Country" bind:value={country} />
	</form>
	{#snippet footer()}
		<Button variant="ghost" onclick={() => (open = false)}>Cancel</Button>
		<Button variant="outlined" onclick={(e) => create(e, false)} loading={submitting}>Add client</Button>
		<Button variant="filled" onclick={(e) => create(e, true)} loading={submitting}>Save &amp; Start Consult</Button>
	{/snippet}
</Dialog>

<Dialog bind:open={removeOpen} title="Remove client">
	<p>Remove {removeTarget?.name}? This cannot be undone.</p>
	{#snippet footer()}
		<Button variant="ghost" onclick={() => (removeOpen = false)}>Cancel</Button>
		<Button variant="filled" onclick={confirmRemove} loading={removing}>Remove</Button>
	{/snippet}
</Dialog>

<style>
	.triage-bar { display: flex; flex-wrap: wrap; gap: .4rem; margin-bottom: var(--space-4); }
	.triage-bar button {
		border: 1px solid var(--line); background: var(--panel); color: var(--muted);
		border-radius: 999px; padding: .35rem .8rem; font: inherit; font-size: var(--text-xs);
		font-weight: 600; cursor: pointer;
	}
	.triage-bar button.on { background: var(--accent-soft); color: var(--accent-ink); border-color: color-mix(in srgb, var(--accent) 35%, transparent); }
	.triage-bar button.warn:not(.on) { color: var(--danger); border-color: color-mix(in srgb, var(--danger) 30%, var(--line)); }
	.client-cell { display: grid; gap: .15rem; }
	.client-name { font-weight: 650; }
	.client-sub { font-size: var(--text-xs); color: var(--muted); }
	.status-pills { display: flex; align-items: center; gap: .45rem; flex-wrap: wrap; }
	.triage-pill {
		display: inline-flex; align-items: center; padding: .15rem .5rem; border-radius: 999px;
		font-size: .72rem; font-weight: 650; text-decoration: none; white-space: nowrap;
	}
	.triage-flag { background: var(--danger-soft); color: var(--danger); }
	.triage-intake { background: var(--accent-soft); color: var(--accent-ink); margin-left: .35rem; }
	.triage-draft { background: color-mix(in srgb, var(--warn) 18%, var(--panel)); color: var(--warn); }
	.triage-muted { font-size: var(--text-xs); color: var(--muted); }
	.row-actions { display: flex; align-items: center; gap: .35rem; justify-content: flex-end; white-space: nowrap; }
</style>
