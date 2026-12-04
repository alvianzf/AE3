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
	let onlyUnviewedIntake = $state(false);
	const displayedClients = $derived(
		onlyUnviewedIntake ? (data.clients ?? []).filter((c: any) => c.has_unviewed_intake) : (data.clients ?? [])
	);

	onMount(() => {
		const prefillName = page.url.searchParams.get('prefill_name');
		const prefillEmail = page.url.searchParams.get('prefill_email');
		const openNew = page.url.searchParams.get('new');
		const filterParam = page.url.searchParams.get('filter');
		if (filterParam === 'intake') {
			onlyUnviewedIntake = true;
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
		{#if onlyUnviewedIntake}
			<Button variant="outlined" onclick={() => (onlyUnviewedIntake = false)}>Showing unviewed intake · Show all</Button>
		{/if}
		<Button variant="filled" onclick={() => (open = true)}><Icon name="plus" size={15} />Add client</Button>
	{/snippet}
	<DataTable
		columns={[{ key: 'name', label: 'Name', sortable: true }, { key: 'email', label: 'Email', sortable: true }, { key: 'country', label: 'Country' }, { key: 'last_session_at', label: 'Last session', sortable: true }, { key: 'actions', label: '' }]}
		rows={displayedClients}
		empty={onlyUnviewedIntake ? 'No clients with unviewed intake.' : 'No clients yet — add your first one.'}
	>
		{#snippet row(c)}
			<td>
				<a href="/practitioner/clients/{c.id}">{c.name}</a>
				{#if c.has_unviewed_intake}<sup class="new-badge" title="New intake response">●</sup>{/if}
			</td>
			<td>{c.email}</td>
			<td>{c.country ?? ''}</td>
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
	.new-badge { color: var(--danger); font-size: .6rem; margin-left: .3rem; }
	.row-actions { display: flex; align-items: center; gap: .35rem; justify-content: flex-end; }
</style>
