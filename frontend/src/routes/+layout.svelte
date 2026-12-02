<script lang="ts">
	import '../app.css';

	import type { Snippet } from 'svelte';
	import Footer from '$lib/components/Footer.svelte';
	import SnowCanvas from '$lib/components/SnowCanvas.svelte';
	import SnowToggle from '$lib/components/SnowToggle.svelte';
	import ThemeToggle from '$lib/components/ThemeToggle.svelte';
	import { auth } from '$lib/stores/auth.svelte';
	import { registerServiceWorker } from '$lib/push';
	import { User } from 'lucide-svelte';

	interface Props {
		children: Snippet;
	}

	let { children }: Props = $props();

	// Header profile label: the signed-in name while we have it, «Профиль»
	// for guests/init (the /me page offers the web-guest login inline).
	const profileLabel = $derived(auth.authenticated && auth.user ? auth.user.display_name : 'Профиль');

	// Mount-time wiring (client-only app): Telegram auto-login (or the guest
	// fallback state) + the PWA service worker.
	$effect(() => {
		void auth.init();
		void registerServiceWorker();
	});
</script>

<div class="flex min-h-dvh flex-col">
	<header class="border-b border-subtle bg-surface">
		<div class="mx-auto flex h-14 w-full max-w-[480px] items-center justify-between gap-2 px-4 md:max-w-[1040px]">
			<div class="flex min-w-0 items-center gap-2.5">
				<a href="/" class="flex shrink-0 items-center gap-2" aria-label="Wenyro — на главную">
					<img
						src="/mascot/wenyro-fox-64.png"
						class="h-8 w-8 rounded-lg ring-1 ring-white/15"
						alt="Лисёнок Wenyro"
					/>
					<span class="text-sm font-extrabold tracking-[0.2em] text-primary sm:tracking-[0.28em]">WENYRO</span>
				</a>
			</div>
			<div class="flex shrink-0 items-center gap-2">
				<a
					href="/pricing"
					class="text-xs font-bold text-secondary transition-colors duration-200 hover:text-primary"
				>
					Тарифы
				</a>
				<a
					href="/me"
					title="Профиль, мои комнаты и вишлист"
					class="inline-flex h-9 max-w-[160px] items-center gap-1.5 rounded-pill border border-subtle bg-elevated px-3 text-xs font-bold text-secondary transition-colors duration-200 hover:text-primary"
				>
					<User size={16} aria-hidden="true" />
					<span class="hidden truncate sm:inline">{profileLabel}</span>
				</a>
				<SnowToggle />
				<ThemeToggle />
			</div>
		</div>
	</header>

	<main class="mx-auto w-full flex-1 px-4 py-6 max-w-[480px] md:max-w-[1040px]">
		{@render children()}
	</main>

	<Footer />
</div>

<SnowCanvas />
