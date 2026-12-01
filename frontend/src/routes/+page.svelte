<script lang="ts">
	import { goto } from '$app/navigation';
	import { api, ApiError, type DrawMode } from '$lib/api';
	import { myRooms } from '$lib/myRooms.svelte';
	import { auth } from '$lib/stores/auth.svelte';
	import { hapticNotification, hapticSelect } from '$lib/telegram';
	import {
		ArrowRight,
		Gift,
		KeyRound,
		LoaderCircle,
		LogIn,
		PartyPopper,
		Sparkles,
		Users
	} from 'lucide-svelte';

	/** rooms.py CODE_ALPHABET — visually unambiguous, no I/L/O/0/1. */
	const CODE_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789';
	const CODE_LENGTH = 8;
	const CODE_PATTERN = new RegExp(`[^${CODE_ALPHABET}]`, 'g');

	const ROOM_MODES: Array<{ value: DrawMode; label: string; hint: string }> = [
		{ value: 'honest', label: 'Честный', hint: 'классический жребий' },
		{ value: 'cupid', label: 'Купидон', hint: 'для близких компаний' },
		{ value: 'director', label: 'Офис', hint: 'организатор видит всё' }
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

	function scrollToCreate(): void {
		document.getElementById('create-room')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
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

	async function submitJoin(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		cleanJoinCode();
		if (joinCode.length !== CODE_LENGTH) {
			joinError = `Код комнаты — ${CODE_LENGTH} символов (буквы и цифры без I, L, O, 0 и 1).`;
			hapticNotification('error');
			return;
		}
		hapticSelect();
		// Existence is verified by the room page itself (Stage 14).
		await goto(`/r/${joinCode}`);
	}
</script>

<div class="space-y-6">
	<!-- Hero: festive pitch + the two primary actions. -->
	<section class="rounded-card border border-subtle bg-surface p-6 sm:p-8">
		<span class="inline-flex items-center gap-2 rounded-pill bg-elevated px-3 py-1 text-xs font-bold text-secondary ring-1 ring-subtle">
			<Gift size={14} class="text-gold" aria-hidden="true" />
			Сезон Тайного Санты открыт
		</span>
		<h1 class="mt-4 text-3xl font-extrabold leading-tight text-primary sm:text-4xl">
			Тайный Санта для команд, друзей и семей
		</h1>
		<p class="mt-3 max-w-prose text-sm leading-6 text-secondary">
			Комната с жребием за минуту: код, бюджет и режим — участники сами подтверждают подарки.
			ИИ-Санта подскажет идеи, анонимный чат сохранит интригу до финала.
		</p>
		<div class="mt-6 flex flex-col gap-3 sm:flex-row">
			<button
				type="button"
				onclick={scrollToCreate}
				class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent"
			>
				<PartyPopper size={18} aria-hidden="true" />
				Создать комнату
			</button>
			<a
				href="/ai-gifts"
				class="inline-flex items-center justify-center gap-2 rounded-btn border border-subtle bg-elevated px-5 py-2.5 text-sm font-bold text-primary transition-colors duration-200 hover:border-accent"
			>
				<Sparkles size={18} class="text-gold" aria-hidden="true" />
				Идеи подарков от ИИ-Санты
			</a>
		</div>
	</section>

	<div class="grid gap-6 md:grid-cols-2">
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
					class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent disabled:opacity-50"
				>
					{#if creating}
						<LoaderCircle size={18} class="animate-spin" aria-hidden="true" />
						Создаём…
					{:else}
						<PartyPopper size={18} aria-hidden="true" />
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
							<KeyRound size={16} aria-hidden="true" />
							Войти
						</button>
					</div>
					<p class="text-xs text-secondary">8 символов — буквы и цифры без I, L, O, 0 и 1.</p>
				</div>
				{#if joinError}
					<p role="alert" class="rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
						{joinError}
					</p>
				{/if}
			</form>

			<div class="mt-6 border-t border-subtle pt-6">
				<div class="flex items-start gap-3">
					<span class="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-pill bg-gold/15 text-gold ring-1 ring-gold/40">
						<Users size={20} aria-hidden="true" />
					</span>
					<div>
						<h3 class="text-sm font-bold text-primary">Как это работает</h3>
						<ol class="mt-2 list-decimal space-y-1 pl-4 text-xs leading-5 text-secondary">
							<li>Организатор создаёт комнату и раздаёт код участникам.</li>
							<li>Каждый заполняет вишлист и входит в комнату по коду.</li>
							<li>Жребий распределяет пары — вы узнаете только своего получателя.</li>
							<li>Анонимный чат с подсказками, пока не наступит момент вручения.</li>
						</ol>
					</div>
				</div>
			</div>
		</section>
	</div>

	<!-- AI Santa teaser → /ai-gifts. -->
	<section class="rounded-card border border-subtle bg-surface p-6">
		<div class="flex flex-col gap-4 sm:flex-row sm:items-center">
			<span class="inline-flex h-12 w-12 shrink-0 items-center justify-center rounded-pill bg-gold/15 text-gold ring-1 ring-gold/40">
				<Sparkles size={24} aria-hidden="true" />
			</span>
			<div class="flex-1">
				<h2 class="text-base font-extrabold text-primary">ИИ-Санта уже подбирает подарки</h2>
				<p class="mt-1 max-w-prose text-sm leading-6 text-secondary">
					Опишите получателя и бюджет — получите 5 идей с ценами и ссылками «найти на Ozon / WB».
					Бесплатно и без регистрации: 3 подбора в день.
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
