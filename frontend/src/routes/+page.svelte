<script lang="ts">
	import { goto } from '$app/navigation';
	import { api, ApiError, type DrawMode } from '$lib/api';
	import { myRooms } from '$lib/myRooms.svelte';
	import { auth } from '$lib/stores/auth.svelte';
	import { hapticNotification, hapticSelect } from '$lib/telegram';
	import { ArrowRight, LoaderCircle, LogIn, X } from 'lucide-svelte';

	/** rooms.py CODE_ALPHABET — visually unambiguous, no I/L/O/0/1. */
	const CODE_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789';
	const CODE_LENGTH = 8;
	const CODE_PATTERN = new RegExp(`[^${CODE_ALPHABET}]`, 'g');

	const ROOM_MODES: Array<{ value: DrawMode; label: string; hint: string }> = [
		{ value: 'honest', label: 'Честный', hint: 'классический жребий' },
		{ value: 'cupid', label: 'Купидон', hint: 'для близких компаний' },
		{ value: 'director', label: 'Офис', hint: 'организатор видит всё' }
	];

	const HERO_POINTS: string[] = [
		'Жребий брошен — и никто не знает, кому дарит, кроме вас',
		'Пожелания видит только назначенный Санта, бюджет задаёт организатор',
		'Анонимный чат подскажет идеи и сохранит интригу до вручения'
	];

	// --- quick create ---------------------------------------------------------
	let title = $state('');
	let budgetMinRaw = $state('');
	let budgetMaxRaw = $state('');
	let drawMode = $state<DrawMode>('honest');
	let creating = $state(false);
	let createError = $state<string | null>(null);
	// The soft auth step: shown when an anonymous guest presses «Создать».
	// Room creation NEVER happens before auth (brief rule).
	let needsAuth = $state(false);
	let guestName = $state('');
	let guestBusy = $state(false);

	// --- join by code ---------------------------------------------------------
	let joinCode = $state('');
	let joinError = $state<string | null>(null);

	function pickMode(mode: DrawMode): void {
		drawMode = mode;
		hapticSelect();
	}

	/** '' → null; a valid integer ₽; anything else → 'invalid'. */
	function parseOptionalBudget(raw: string): number | null | 'invalid' {
		const text = raw.trim();
		if (text === '') return null;
		const value = Number.parseInt(text, 10);
		return Number.isFinite(value) && value >= 0 && String(value) === text ? value : 'invalid';
	}

	function roomCreateError(err: unknown): string {
		if (err instanceof ApiError) {
			if (err.status === 422) {
				return 'Проверьте поля: название до 200 символов, бюджет — целые числа в рублях, «до» не меньше «от».';
			}
			if (err.status === 402) {
				return 'Платные тарифы пока недоступны — создайте комнату на бесплатном.';
			}
			return 'Не удалось создать комнату. Попробуйте ещё раз.';
		}
		return 'Сервис недоступен — проверьте соединение и попробуйте ещё раз.';
	}

	async function createRoom(): Promise<void> {
		const budgetMin = parseOptionalBudget(budgetMinRaw);
		const budgetMax = parseOptionalBudget(budgetMaxRaw);
		if (budgetMin === 'invalid' || budgetMax === 'invalid') {
			createError = 'Бюджет — целые числа в рублях, например 500 и 2000.';
			return;
		}
		if (budgetMin !== null && budgetMax !== null && budgetMax < budgetMin) {
			createError = 'Максимальный бюджет не может быть меньше минимального.';
			return;
		}

		creating = true;
		createError = null;
		try {
			const room = await api.rooms.create({
				title: title.trim(),
				budget_min: budgetMin ?? undefined,
				budget_max: budgetMax ?? undefined,
				draw_mode: drawMode
			});
			myRooms.remember(room.code, room.title, true);
			hapticNotification('success');
			await goto(`/r/${room.code}`);
		} catch (err) {
			createError = roomCreateError(err);
			hapticNotification('error');
			creating = false;
		}
	}

	async function submitCreate(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		if (creating) return;
		if (title.trim().length === 0) {
			createError = 'Введите название комнаты — например, «Новый год в отделе».';
			return;
		}
		if (!auth.authenticated) {
			if (auth.phase === 'loading' || auth.phase === 'init') {
				createError = 'Определяем способ входа — секунду…';
				return;
			}
			// Anonymous guest: gently ask for a name first (web-guest), then
			// the submit handler continues into room creation.
			needsAuth = true;
			createError = null;
			return;
		}
		await createRoom();
	}

	async function guestThenCreate(): Promise<void> {
		const name = guestName.trim();
		if (!name || guestBusy) return;
		guestBusy = true;
		createError = null;
		try {
			await auth.loginGuest(name);
			guestName = '';
			await createRoom();
		} catch {
			// auth.error carries the reason (e.g. an empty name → 422);
			// the step renders it — nothing to do here.
		} finally {
			guestBusy = false;
		}
	}

	function guestNameKeydown(event: KeyboardEvent): void {
		// Enter must submit the guest step, not the surrounding create form.
		if (event.key === 'Enter') {
			event.preventDefault();
			void guestThenCreate();
		}
	}

	function cleanJoinCode(): void {
		joinCode = joinCode.toUpperCase().replace(CODE_PATTERN, '').slice(0, CODE_LENGTH);
		joinError = null;
	}

	// --- gift-unwrapping demo (Stage 17): no auth, no API — pure CSS theater.

	let demoOpen = $state(false);
	let demoBoxOpen = $state(false);
	let demoTimer: ReturnType<typeof setTimeout> | null = null;
	const reducedMotion =
		typeof window !== 'undefined' &&
		window.matchMedia('(prefers-reduced-motion: reduce)').matches;

	function openDemo(): void {
		demoOpen = true;
		demoBoxOpen = false;
		hapticSelect();
		if (reducedMotion) {
			// Final frame, no animation.
			demoBoxOpen = true;
			return;
		}
		demoTimer = setTimeout(() => (demoBoxOpen = true), 350);
	}

	function replayDemo(): void {
		demoBoxOpen = false;
		if (reducedMotion) {
			demoBoxOpen = true;
			return;
		}
		if (demoTimer !== null) clearTimeout(demoTimer);
		demoTimer = setTimeout(() => (demoBoxOpen = true), 350);
	}

	function closeDemo(): void {
		demoOpen = false;
		if (demoTimer !== null) clearTimeout(demoTimer);
	}

	function demoKeydown(event: KeyboardEvent): void {
		if (demoOpen && event.key === 'Escape') closeDemo();
	}

	async function submitJoin(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		cleanJoinCode();
		if (joinCode.length !== CODE_LENGTH) {
			joinError = `В коде ${CODE_LENGTH} символов — проверьте, не потерялся ли один.`;
			hapticNotification('error');
			return;
		}
		hapticSelect();
		// Existence is verified by the room page itself (Stage 14).
		await goto(`/r/${joinCode}`);
	}

	$effect(() => {
		return () => {
			if (demoTimer !== null) clearTimeout(demoTimer);
		};
	});
</script>

<div class="stagger space-y-6">
	<!-- Desktop: hero on the left, the create form right beside it.
	     On phones the form follows the hero immediately — one red CTA total. -->
	<div class="grid gap-6 md:grid-cols-2 md:items-start">
		<section class="rounded-card border border-subtle bg-surface p-6 sm:p-8">
			<span class="inline-flex items-center rounded-pill bg-elevated px-3 py-1 text-xs font-bold text-secondary ring-1 ring-subtle">
				Сезон Тайного Санты открыт
			</span>
			<h1 class="mt-4 text-3xl font-extrabold leading-tight text-primary sm:text-4xl">
				Тайный Санта для команд, друзей и семей
			</h1>
			<p class="mt-3 max-w-prose text-sm leading-6 text-secondary">
				Соберите компанию за минуту: название, бюджет и режим — остальное сделает жребий.
				Годится для офиса, класса или большой семьи.
			</p>
			<ul class="mt-5 flex flex-col gap-2.5">
				{#each HERO_POINTS as point (point)}
					<li class="flex gap-2.5 text-sm leading-6 text-secondary">
						<span class="mt-2.5 h-1.5 w-1.5 shrink-0 rounded-pill bg-gold" aria-hidden="true"></span>
						{point}
					</li>
				{/each}
			</ul>
			<a
				href="/ai-gifts"
				class="mt-6 inline-flex items-center justify-center gap-2 rounded-btn border border-subtle bg-elevated px-5 py-2.5 text-sm font-bold text-primary transition-colors duration-200 hover:border-accent"
			>
				Идеи подарков от ИИ-Санты
				<ArrowRight size={18} aria-hidden="true" />
			</a>
			<button
				type="button"
				onclick={openDemo}
				class="mt-3 inline-flex items-center justify-center rounded-btn border border-gold bg-gold/15 px-5 py-2 text-sm font-bold text-primary transition-colors duration-200 hover:border-gold"
			>
				Посмотреть, как открывается подарок
			</button>
		</section>

		<!-- Quick create: exactly three fields. -->
		<section id="create-room" class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">Новая комната</h2>
			<form onsubmit={submitCreate} class="mt-4 flex flex-col gap-4" novalidate>
				<div class="flex flex-col gap-2">
					<label for="room-title" class="text-xs font-bold text-secondary">Название</label>
					<input
						id="room-title"
						bind:value={title}
						required
						maxlength="200"
						placeholder="Новый год в отделе"
						class="w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
					/>
				</div>

				<fieldset class="flex flex-col gap-2">
					<legend class="text-xs font-bold text-secondary">Бюджет, ₽ (необязательно)</legend>
					<div class="grid grid-cols-2 gap-3">
						<div class="flex flex-col gap-1.5">
							<label for="room-budget-min" class="text-xs text-secondary">от</label>
							<input
								id="room-budget-min"
								bind:value={budgetMinRaw}
								inputmode="numeric"
								pattern="[0-9]*"
								placeholder="500"
								class="mono w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
							/>
						</div>
						<div class="flex flex-col gap-1.5">
							<label for="room-budget-max" class="text-xs text-secondary">до</label>
							<input
								id="room-budget-max"
								bind:value={budgetMaxRaw}
								inputmode="numeric"
								pattern="[0-9]*"
								placeholder="2000"
								class="mono w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
							/>
						</div>
					</div>
				</fieldset>

				<fieldset class="flex flex-col gap-2">
					<legend class="text-xs font-bold text-secondary">Режим жребия</legend>
					<div class="grid grid-cols-3 gap-2">
						{#each ROOM_MODES as mode (mode.value)}
							<button
								type="button"
								onclick={() => pickMode(mode.value)}
								aria-pressed={drawMode === mode.value}
								class="rounded-btn border px-2 py-2.5 text-center transition-colors duration-200 {drawMode === mode.value ? 'border-accent text-primary' : 'border-subtle text-secondary hover:text-primary'}"
							>
								<span class="block text-xs font-bold">{mode.label}</span>
								<span class="mt-0.5 block text-xs font-medium opacity-80">{mode.hint}</span>
							</button>
						{/each}
					</div>
				</fieldset>

				{#if needsAuth && !auth.authenticated}
					<!-- Soft web-guest step: the room is created only after this. -->
					<div class="rounded-input border border-gold/40 bg-gold/10 p-3">
						<p class="text-xs font-bold text-primary">Сначала представьтесь</p>
						<p class="mt-1 text-xs text-secondary">
							{auth.kind === 'telegram'
								? 'Завершаем вход через Telegram…'
								: 'Вы вне Telegram — войдите как веб-гость, это одно поле.'}
						</p>
						{#if auth.kind !== 'telegram'}
							<div class="mt-3 flex flex-col gap-2 sm:flex-row">
								<label for="guest-name" class="sr-only">Имя</label>
								<input
									id="guest-name"
									bind:value={guestName}
									required
									minlength="1"
									placeholder="Ваше имя"
									onkeydown={guestNameKeydown}
									class="w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
								/>
								<button
									type="button"
									onclick={() => void guestThenCreate()}
									disabled={guestBusy}
									class="inline-flex shrink-0 items-center justify-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent disabled:opacity-50"
								>
									{#if guestBusy}
										<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
										Готовим комнату…
									{:else}
										<LogIn size={16} aria-hidden="true" />
										Войти и создать
									{/if}
								</button>
							</div>
							{#if auth.error}
								<p class="mt-2 text-xs text-accent">Не удалось войти: {auth.error}. Попробуйте ещё раз.</p>
							{/if}
						{/if}
					</div>
				{/if}

				{#if createError}
					<p role="alert" class="rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
						{createError}
					</p>
				{/if}

				<button
					type="submit"
					disabled={creating}
					class="cta-shimmer inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent disabled:opacity-50"
				>
					{#if creating}
						<LoaderCircle size={18} class="animate-spin" aria-hidden="true" />
						Создаём…
					{:else}
						Создать комнату
					{/if}
				</button>
			</form>
		</section>

		<!-- Join by code. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">Вход по коду</h2>
			<form onsubmit={submitJoin} class="mt-4 flex flex-col gap-4" novalidate>
				<div class="flex flex-col gap-2">
					<label for="join-code" class="text-xs font-bold text-secondary">Код комнаты</label>
					<div class="flex gap-2">
						<input
							id="join-code"
							bind:value={joinCode}
							oninput={cleanJoinCode}
							autocomplete="off"
							spellcheck="false"
							/* size=8 (the code length) keeps the input's intrinsic width
							   below the 390px mobile viewport; with the default size=20
							   the 0.3em tracking makes the whole page 431px wide
							   (horizontal scroll on phones — caught by the visual gate). */
							size="8"
							placeholder="K7MNP2WX"
							class="mono min-w-0 flex-1 rounded-input border border-subtle bg-elevated px-3 py-2 text-base tracking-[0.3em] text-primary placeholder:font-sans placeholder:text-secondary placeholder:tracking-normal"
						/>
						<button
							type="submit"
							class="inline-flex shrink-0 items-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent"
						>
							Войти
						</button>
					</div>
				</div>
				{#if joinError}
					<p role="alert" class="rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
						{joinError}
					</p>
				{/if}
			</form>
		</section>
	</div>

	<!-- AI Santa teaser → /ai-gifts. -->
	<section class="rounded-card border border-subtle bg-surface p-6">
		<div class="flex flex-col gap-4 sm:flex-row sm:items-center">
			<div class="flex-1">
				<h2 class="text-base font-extrabold text-primary">Не знаете, что подарить?</h2>
				<p class="mt-1 max-w-prose text-sm leading-6 text-secondary">
					Опишите получателя и бюджет — ИИ-Санта предложит пять идей с ценами
					и ссылками на Ozon и Wildberries. Бесплатно, без входа: 3 подбора в день.
				</p>
			</div>
			<a
				href="/ai-gifts"
				class="inline-flex shrink-0 items-center justify-center gap-2 rounded-btn border border-subtle bg-elevated px-5 py-2.5 text-sm font-bold text-primary transition-colors duration-200 hover:border-accent"
			>
				Открыть подборщик
				<ArrowRight size={18} aria-hidden="true" />
			</a>
		</div>
	</section>
</div>

<svelte:window onkeydown={demoKeydown} />

{#if demoOpen}
	<!-- Demo modal: the same CSS-3D unwrapping ceremony as /r/[code], with
	     zero auth and zero API calls. Closes via ×, overlay click or Esc. -->
	<div class="fixed inset-0 z-50 flex items-center justify-center p-4">		<button
			type="button"
			class="absolute inset-0 bg-base/80 backdrop-blur-sm"
			aria-label="Закрыть демо"
			onclick={closeDemo}
		></button>
		<div
			role="dialog"
			aria-modal="true"
			aria-label="Демо: открытие подарка"
			class="relative flex w-full max-w-[420px] flex-col items-center rounded-card border border-subtle bg-surface p-6"
		>
			<button
				type="button"
				onclick={closeDemo}
				aria-label="Закрыть"
				class="absolute right-3 top-3 inline-flex h-9 w-9 items-center justify-center rounded-pill border border-subtle bg-elevated text-secondary transition-colors duration-200 hover:text-primary"
			>
				<X size={18} aria-hidden="true" />
			</button>
			<h2 class="text-base font-extrabold text-primary">Так раскрывается ваш подарок</h2>
			<p class="mt-1 text-center text-xs text-secondary">
				Назначение скрыто до последнего момента — откроется только вам.
			</p>
			<div class="demo-stage">
				<button
					type="button"
					class="giftbox-float"
					class:open={demoBoxOpen}
					onclick={replayDemo}
					aria-label="Открыть коробку ещё раз"
				>
					<span class="giftbox" class:open={demoBoxOpen}>
						<span class="giftbox-body"></span>
						<span class="giftbox-ribbon-v"></span>
						<span class="giftbox-lid"></span>
						<span class="giftbox-glint"></span>
					</span>
				</button>
				<span class="giftbox-shadow" class:open={demoBoxOpen}></span>
			</div>
			<p class="text-center text-sm font-bold text-primary">
				{demoBoxOpen ? 'Назначение открыто — только ваш секрет.' : 'Нажмите на коробку — или подождите, она сама.'}
			</p>
			<button
				type="button"
				onclick={replayDemo}
				class="mt-4 inline-flex items-center justify-center rounded-btn border border-subtle bg-elevated px-4 py-2 text-sm font-bold text-primary transition-colors duration-200 hover:border-accent"
			>
				Ещё раз
			</button>
		</div>
	</div>
{/if}

<style>
	/*
	 * Demo unwrapping — the same pure-CSS 3D ceremony as /r/[code] (theme
	 * tokens only; color-mix keeps light themes light).
	 */
	.demo-stage {
		display: flex;
		flex-direction: column;
		align-items: center;
		padding: 28px 0 8px;
		perspective: 900px;
	}

	.giftbox-float {
		position: relative;
		border: 0;
		padding: 0;
		background: transparent;
		cursor: pointer;
		animation: giftbox-float 3.4s ease-in-out infinite;
	}

	.giftbox-float.open {
		animation: none;
	}

	.giftbox {
		position: relative;
		display: block;
		width: 170px;
		height: 145px;
		transform-style: preserve-3d;
		transition: transform 0.8s cubic-bezier(0.24, 0.9, 0.34, 1);
	}

	.giftbox.open {
		transform: rotateX(12deg) rotateY(-10deg) translateZ(8px);
	}

	.giftbox-body {
		position: absolute;
		inset: 30px 10px 0;
		background: var(--bg-elevated);
		border: 1px solid var(--border-subtle);
		border-radius: 4px 4px 14px 14px;
		box-shadow:
			inset 0 -16px 24px color-mix(in srgb, var(--bg-base) 45%, transparent),
			inset 0 6px 12px color-mix(in srgb, var(--snow-rgb) 6%, transparent);
	}

	.giftbox-ribbon-v {
		position: absolute;
		top: 30px;
		bottom: 0;
		left: 50%;
		width: 18px;
		margin-left: -9px;
		background: var(--accent-gold);
		border-radius: 0 0 6px 6px;
		opacity: 0.92;
	}

	.giftbox-lid {
		position: absolute;
		inset: 4px 5px auto;
		height: 30px;
		background: var(--bg-elevated);
		border: 1px solid var(--border-subtle);
		border-radius: 9px;
		transform-origin: 50% 100%;
		transition:
			transform 0.7s cubic-bezier(0.3, 0.9, 0.35, 1),
			translate 0.7s cubic-bezier(0.3, 0.9, 0.35, 1);
		z-index: 2;
	}

	.giftbox-lid::after {
		content: '';
		position: absolute;
		top: 0;
		bottom: 0;
		left: 50%;
		width: 18px;
		transform: translateX(-50%);
		background: var(--accent-gold);
		opacity: 0.92;
		border-radius: 8px 8px 0 0;
	}

	.giftbox-lid::before {
		content: '';
		position: absolute;
		top: -12px;
		left: 50%;
		width: 30px;
		height: 14px;
		transform: translateX(-50%) rotate(-6deg);
		background: var(--accent-gold);
		border-radius: 9999px;
		box-shadow: 4px -3px 0 -2px color-mix(in srgb, var(--accent-gold) 82%, var(--bg-base));
	}

	.giftbox.open .giftbox-lid {
		transform: rotateX(-104deg) translateZ(4px) translateY(-6px);
	}

	.giftbox-glint {
		position: absolute;
		inset: 0;
		z-index: 3;
		overflow: hidden;
		border-radius: 14px;
		pointer-events: none;
	}

	.giftbox-glint::before {
		content: '';
		position: absolute;
		top: -30%;
		left: -60%;
		width: 46%;
		height: 160%;
		transform: skewX(-18deg);
		background: linear-gradient(
			90deg,
			transparent,
			rgba(var(--snow-rgb), 0.32),
			transparent
		);
		animation: giftbox-shine 3.2s ease-in-out infinite;
	}

	.giftbox.open .giftbox-glint::before {
		animation: none;
		opacity: 0;
	}

	.giftbox-shadow {
		display: block;
		width: 145px;
		height: 14px;
		margin-top: 12px;
		border-radius: 50%;
		background: color-mix(in srgb, var(--bg-base) 55%, transparent);
		filter: blur(6px);
		transition: transform 0.7s ease, opacity 0.7s ease;
	}

	.giftbox-shadow.open {
		transform: scale(0.82);
		opacity: 0.7;
	}

	@keyframes giftbox-float {
		0%,
		100% {
			transform: translateY(0);
		}
		50% {
			transform: translateY(-8px);
		}
	}

	@keyframes giftbox-shine {
		0%,
		55% {
			left: -60%;
		}
		90%,
		100% {
			left: 130%;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.giftbox,
		.giftbox-lid,
		.giftbox-shadow {
			transition: none;
		}
		.giftbox-float,
		.giftbox-glint::before {
			animation: none;
		}
	}
</style>
