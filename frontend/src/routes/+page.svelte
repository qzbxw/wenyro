<script lang="ts">
	import { THEMES, theme, type ThemeName } from '$lib/stores/theme.svelte';
	import { snow } from '$lib/stores/snow.svelte';
	import { auth } from '$lib/stores/auth.svelte';

	const THEME_LABELS: Record<ThemeName, string> = {
		midnight_velvet: 'Midnight Velvet',
		frosted_porcelain: 'Frosted Porcelain',
		nordic_pine: 'Nordic Pine',
		cupid_rose: 'Cupid Rose'
	};

	// A room-code style sample (CODE_ALPHABET, 8 chars — rooms.py).
	const SAMPLE_CODE = 'K7MNP2WX';
</script>

<div class="space-y-6">
	<section class="rounded-card border border-subtle bg-surface p-6">
		<h1 class="text-2xl font-extrabold text-primary">Wenyro работает</h1>
		<p class="mt-2 text-sm text-secondary">
			Каркас Этапа 12: дизайн-система, снег, PWA и авто-логин Telegram Mini App.
			Полная главная появится на Этапе 13.
		</p>
		<p class="mt-3 text-xs text-secondary">
			Статус:
			{#if auth.phase === 'loading' || auth.phase === 'init'}
				определяем способ входа…
			{:else if auth.authenticated}
				вы вошли{auth.kind === 'telegram' ? ' через Telegram' : ' как веб-гость'}
				{#if auth.user} — {auth.user.display_name}{/if}
			{:else}
				аноним (доступен гостевой вход)
			{/if}
			· снег {snow.enabled ? 'включён' : 'выключен'} · тема {THEME_LABELS[theme.current]}
		</p>
	</section>

	<section class="rounded-card border border-subtle bg-surface p-6">
		<h2 class="mb-4 text-sm font-bold uppercase tracking-widest text-secondary">
			Дизайн-токены
		</h2>

		<div class="flex flex-wrap items-center gap-3">
			<button
				type="button"
				class="rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent"
			>
				Основная кнопка (CTA)
			</button>
			<button
				type="button"
				class="rounded-btn border border-subtle bg-elevated px-5 py-2.5 text-sm font-bold text-primary"
			>
				Вторичная кнопка
			</button>
			<span
				class="rounded-pill bg-elevated px-3 py-1 text-xs font-bold text-gold ring-1 ring-gold/40"
			>
				CUPID PLUS · премиум
			</span>
			<span class="text-sm font-bold text-success">Успех ✓</span>
		</div>

		<div class="mt-6 grid grid-cols-3 gap-3 text-center text-xs">
			<div class="rounded-input bg-base p-3 text-secondary">bg-base</div>
			<div class="rounded-input bg-surface p-3 text-primary ring-1 ring-subtle">bg-surface</div>
			<div class="rounded-input bg-elevated p-3 text-primary">bg-elevated</div>
		</div>

		<div class="mt-6 flex flex-col gap-2">
			<label for="demo-input" class="text-xs font-bold text-secondary">Инпут (radius-input)</label>
			<input
				id="demo-input"
				placeholder="Например: новые наушники"
				class="rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
			/>
		</div>

		<div class="mt-6 flex items-center gap-3">
			<span class="text-xs font-bold text-secondary">Код комнаты:</span>
			<code class="mono rounded-pill bg-elevated px-3 py-1 text-sm tracking-widest text-primary">
				{SAMPLE_CODE}
			</code>
			<span class="mono text-sm text-secondary">1 500 ₽</span>
		</div>
	</section>

	<section class="rounded-card border border-subtle bg-surface p-6">
		<h2 class="mb-4 text-sm font-bold uppercase tracking-widest text-secondary">
			Темы (мгновенно, без перезагрузки)
		</h2>
		<div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
			{#each THEMES as name (name)}
				<button
					type="button"
					onclick={() => theme.set(name)}
					aria-pressed={theme.current === name}
					class="rounded-btn border px-3 py-3 text-xs font-bold transition-colors duration-200 {theme.current === name ? 'border-accent text-primary' : 'border-subtle text-secondary'}"
				>
					{THEME_LABELS[name]}
				</button>
			{/each}
		</div>
	</section>
</div>
