<script lang="ts">
	import '../app.css';

	import type { Snippet } from 'svelte';
	import SnowCanvas from '$lib/components/SnowCanvas.svelte';
	import SnowToggle from '$lib/components/SnowToggle.svelte';
	import ThemeToggle from '$lib/components/ThemeToggle.svelte';
	import { auth } from '$lib/stores/auth.svelte';
	import { registerServiceWorker } from '$lib/push';

	interface Props {
		children: Snippet;
	}

	let { children }: Props = $props();

	let guestName = $state('');

	// Mount-time wiring (client-only app): Telegram auto-login (or the guest
	// fallback state) + the PWA service worker.
	$effect(() => {
		void auth.init();
		void registerServiceWorker();
	});

	async function submitGuest(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		const name = guestName.trim();
		if (!name || auth.phase === 'loading') return;
		try {
			await auth.loginGuest(name);
			guestName = '';
		} catch {
			// auth.error already carries the reason; the form renders it.
		}
	}
</script>

<div class="flex min-h-dvh flex-col">
	<header class="border-b border-subtle bg-surface">
		<div class="mx-auto flex h-14 w-full max-w-[480px] items-center justify-between gap-2 px-4 md:max-w-[1040px]">
			<a href="/" class="text-sm font-extrabold tracking-[0.28em] text-primary">
				WENYRO
			</a>
			<div class="flex items-center gap-2">
				<SnowToggle />
				<ThemeToggle />
			</div>
		</div>
	</header>

	<main class="mx-auto w-full flex-1 px-4 py-6 max-w-[480px] md:max-w-[1040px]">
		{#if auth.kind === 'anonymous'}
			<!-- Stage 12 UI-minimum: the full auth page arrives in Stage 13. -->
			<form onsubmit={submitGuest} class="mb-6 rounded-card border border-subtle bg-surface p-4">
				<p class="mb-3 text-sm text-secondary">
					Вы вне Telegram — войдите как веб-гость, чтобы продолжить.
				</p>
				<div class="flex flex-col gap-3 sm:flex-row">
					<label for="guest-name" class="sr-only">Имя</label>
					<input
						id="guest-name"
						bind:value={guestName}
						required
						minlength="1"
						placeholder="Ваше имя"
						class="w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
					/>
					<button
						type="submit"
						disabled={auth.phase === 'loading'}
						class="shrink-0 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent disabled:opacity-50"
					>
						{auth.phase === 'loading' ? 'Входим…' : 'Войти как гость'}
					</button>
				</div>
				{#if auth.error}
					<p class="mt-2 text-xs text-accent">{auth.error}</p>
				{/if}
			</form>
		{/if}
		{@render children()}
	</main>

	<footer class="border-t border-subtle">
		<!-- Compliance footer placeholder — the real one arrives in Stage 13. -->
		<div class="mx-auto max-w-[480px] px-4 py-6 text-center text-xs text-secondary md:max-w-[1040px]">
			Wenyro — тайный Санта. Футер с комплаенс-ссылками появится на Этапе 13.
		</div>
	</footer>
</div>

<SnowCanvas />
