<script lang="ts">
	import { api, ApiError, type RoomStatus } from '$lib/api';
	import { BOT_USERNAME } from '$lib/config';
	import { myRooms } from '$lib/myRooms.svelte';
	import { subscribeToPush } from '$lib/push';
	import { auth } from '$lib/stores/auth.svelte';
	import { hapticNotification, hapticSelect } from '$lib/telegram';
	import { untrack } from 'svelte';
	import WishlistEditor from '$lib/components/WishlistEditor.svelte';
	import {
		BadgeCheck,
		Bell,
		BellRing,
		Check,
		Copy,
		Gift,
		Info,
		KeyRound,
		LoaderCircle,
		LogIn,
		LogOut,
		Send,
		Smartphone,
		Users,
		X
	} from 'lucide-svelte';

	/** Correct Russian plural forms for the participants counter. */
	function pluralParticipants(count: number): string {
		const mod10 = count % 10;
		const mod100 = count % 100;
		if (mod10 === 1 && mod100 !== 11) return `${count} участник`;
		if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return `${count} участника`;
		return `${count} участников`;
	}

	// --- guest gate -----------------------------------------------------------
	let guestName = $state('');
	let guestBusy = $state(false);

	// --- my rooms (device-local compromise, see myRooms.svelte.ts) ------------
	interface RoomRow {
		code: string;
		title: string;
		/** Live values from GET /rooms/{code}; null when only the local snapshot exists. */
		status: RoomStatus | null;
		participants: number | null;
		missing: boolean;
	}
	let roomRows = $state<RoomRow[]>([]);
	let roomsLoading = $state(false);

	// --- wishlist (shared editor component; /me = the permanent list) ---------
	let showWishlistForm = $state(false);

	// --- telegram link ----------------------------------------------------------
	let linkToken = $state<string | null>(null);
	let linkMinutes = $state<number | null>(null);
	let linkBusy = $state(false);
	let linkError = $state<string | null>(null);
	let linkCopied = $state(false);

	// --- push --------------------------------------------------------------------
	type PushProbe = 'checking' | 'enabled' | 'disabled' | 'unreachable';
	let pushProbe = $state<PushProbe>('checking');
	let pushBusy = $state(false);
	let pushMessage = $state<string | null>(null);
	let pushSubscribed = $state(false);

	// iOS Safari: soft hint only when NOT installed as a PWA.
	const isIOS = typeof navigator !== 'undefined' && /iphone|ipad|ipod/i.test(navigator.userAgent);
	const isStandalone =
		typeof window !== 'undefined' &&
		(window.matchMedia('(display-mode: standalone)').matches ||
			(navigator as Navigator & { standalone?: boolean }).standalone === true);

	const telegramLinked = $derived(auth.user !== null && auth.user.telegram_id !== null);
	const deepLink = $derived(linkToken !== null ? `https://t.me/${BOT_USERNAME}?start=link_${linkToken}` : null);

	// Auth-gated data load: runs once per authenticated-session flip. untrack
	// keeps the loader's reads (myRooms.rooms) from widening this effect —
	// otherwise every forgetRoom() would re-run the whole load.
	$effect(() => {
		if (!auth.authenticated) return;
		untrack(() => {
			void loadMyRooms();
			void probePush();
		});
	});

	// --- guest gate ---------------------------------------------------------------

	async function submitGuestLogin(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		const name = guestName.trim();
		if (!name || guestBusy) return;
		guestBusy = true;
		try {
			await auth.loginGuest(name);
			guestName = '';
		} catch {
			// auth.error is rendered below the field.
		} finally {
			guestBusy = false;
		}
	}

	// --- my rooms -------------------------------------------------------------------

	async function loadMyRooms(): Promise<void> {
		const refs = myRooms.rooms;
		if (refs.length === 0) {
			roomRows = [];
			return;
		}
		roomsLoading = true;
		const results = await Promise.allSettled(refs.map((ref) => api.rooms.get(ref.code)));
		roomRows = refs.map((ref, index) => {
			const result = results[index];
			if (result.status === 'fulfilled') {
				return {
					code: result.value.code,
					title: result.value.title,
					status: result.value.status,
					participants: result.value.participants_count,
					missing: false
				};
			}
			const reason = result.reason;
			return {
				code: ref.code,
				title: ref.title,
				status: null,
				participants: null,
				// 404 room_not_found → the room is gone; other failures keep the
				// snapshot visible (the API may simply be down).
				missing: reason instanceof ApiError && reason.status === 404
			};
		});
		roomsLoading = false;
	}

	function forgetRoom(code: string): void {
		myRooms.forget(code);
		roomRows = roomRows.filter((row) => row.code !== code);
		hapticSelect();
	}

	// --- telegram link --------------------------------------------------------------------

	async function startLink(): Promise<void> {
		if (linkBusy) return;
		linkBusy = true;
		linkError = null;
		linkCopied = false;
		try {
			const response = await api.auth.linkToken();
			linkToken = response.link_token;
			linkMinutes = Math.max(1, Math.round(response.expires_in / 60));
		} catch {
			linkError = 'Не удалось создать ссылку привязки — попробуйте ещё раз.';
		} finally {
			linkBusy = false;
		}
	}

	async function copyDeepLink(): Promise<void> {
		if (deepLink === null) return;
		try {
			await navigator.clipboard.writeText(deepLink);
			linkCopied = true;
			hapticNotification('success');
		} catch {
			linkCopied = false;
		}
	}

	/** After the user presses Start in the bot, re-read /auth/me for the linked status. */
	async function refreshProfile(): Promise<void> {
		try {
			auth.user = await api.auth.me();
			if (telegramLinked) {
				linkToken = null;
				hapticNotification('success');
			}
		} catch {
			// Silent: the status just stays unlinked; the user can retry.
		}
	}

	// --- push ---------------------------------------------------------------------------------

	async function probePush(): Promise<void> {
		pushProbe = 'checking';
		try {
			const { public_key } = await api.push.vapidKey();
			pushProbe = public_key === '' ? 'disabled' : 'enabled';
		} catch {
			// Backend unreachable ≠ push disabled, but the button must not lie
			// about availability either — retry quietly later.
			pushProbe = 'unreachable';
		}
	}

	async function enablePush(): Promise<void> {
		if (pushBusy) return;
		if (typeof window === 'undefined' || !('Notification' in window) || !('serviceWorker' in navigator)) {
			pushMessage = 'Этот браузер не поддерживает веб-уведомления.';
			return;
		}
		pushBusy = true;
		pushMessage = null;
		try {
			const permission = await Notification.requestPermission();
			if (permission !== 'granted') {
				pushMessage = 'Разрешение не выдано — включите уведомления для сайта в настройках браузера.';
				hapticNotification('error');
				return;
			}
			const result = await subscribeToPush();
			if (!result.available) {
				pushMessage = 'Сервер уведомлений ещё не настроен — попробуйте позже.';
				return;
			}
			pushSubscribed = true;
			pushMessage = 'Уведомления включены — напомним о жребии и подарках.';
			hapticNotification('success');
		} catch {
			pushMessage = 'Не удалось включить уведомления — попробуйте ещё раз.';
			hapticNotification('error');
		} finally {
			pushBusy = false;
		}
	}

	function logout(): void {
		auth.logout();
		hapticSelect();
	}
</script>

<svelte:head>
	<title>Профиль · Wenyro</title>
</svelte:head>

<div class="space-y-6">
	{#if auth.phase === 'init' || auth.phase === 'loading'}
		<section class="rounded-card border border-subtle bg-surface p-6">
			<p class="flex items-center gap-2 text-sm text-secondary">
				<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
				Проверяем способ входа…
			</p>
		</section>
	{:else if !auth.authenticated}
		<!-- Guest gate: /me needs auth — offer the web-guest login inline. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h1 class="text-2xl font-extrabold text-primary">Профиль</h1>
			<p class="mt-2 text-sm text-secondary">
				Профиль доступен после входа. Внутри Telegram Mini App вы входите автоматически;
				на вебе — просто представьтесь.
			</p>
			<form onsubmit={submitGuestLogin} class="mt-4 flex flex-col gap-3 sm:flex-row">
				<label for="me-guest-name" class="sr-only">Имя</label>
				<input
					id="me-guest-name"
					bind:value={guestName}
					required
					minlength="1"
					placeholder="Ваше имя"
					class="w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
				/>
				<button
					type="submit"
					disabled={guestBusy}
					class="inline-flex shrink-0 items-center justify-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent disabled:opacity-50"
				>
					{#if guestBusy}
						<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
						Входим…
					{:else}
						<LogIn size={16} aria-hidden="true" />
						Войти как веб-гость
					{/if}
				</button>
			</form>
			{#if auth.error}
				<p class="mt-2 text-xs text-accent">Не удалось войти: {auth.error}</p>
			{/if}
			<a href="/" class="mt-4 inline-block text-xs text-secondary underline underline-offset-4 hover:text-primary">
				← На главную
			</a>
		</section>
	{:else if auth.user}
		<!-- Authenticated profile. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<div class="flex items-center gap-4">
				{#if auth.user.avatar_url}
					<img src={auth.user.avatar_url} alt="" class="h-14 w-14 shrink-0 rounded-pill object-cover ring-1 ring-subtle" />
				{:else}
					<span class="flex h-14 w-14 shrink-0 items-center justify-center rounded-pill bg-elevated text-xl font-extrabold text-primary ring-1 ring-subtle">
						{auth.user.display_name.slice(0, 1).toUpperCase()}
					</span>
				{/if}
				<div class="min-w-0">
					<h1 class="truncate text-xl font-extrabold text-primary">{auth.user.display_name}</h1>
					<p class="mt-1 text-xs text-secondary">
						{auth.kind === 'telegram' ? 'вход через Telegram' : 'вход как веб-гость'}
					</p>
				</div>
			</div>
			<div class="mt-4 flex flex-wrap items-center gap-3">
				{#if telegramLinked}
					<span class="inline-flex items-center gap-1.5 rounded-pill bg-success/15 px-3 py-1 text-xs font-bold text-success ring-1 ring-success/40">
						<BadgeCheck size={14} aria-hidden="true" />
						Telegram привязан{auth.user.telegram_username ? ` · @${auth.user.telegram_username}` : ''}
					</span>
				{:else}
					<span class="inline-flex items-center gap-1.5 rounded-pill bg-elevated px-3 py-1 text-xs font-bold text-secondary ring-1 ring-subtle">
						<Info size={14} aria-hidden="true" />
						Telegram не привязан
					</span>
				{/if}
				<button
					type="button"
					onclick={logout}
					class="ml-auto inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-elevated px-3 py-1.5 text-xs font-bold text-secondary transition-colors duration-200 hover:text-primary"
				>
					<LogOut size={14} aria-hidden="true" />
					Выйти
				</button>
			</div>
		</section>

		<!-- My rooms: LOCAL device list (the backend has no "my rooms" endpoint). -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="flex items-center gap-2 text-sm font-bold uppercase tracking-widest text-secondary">
				<Users size={16} aria-hidden="true" />
				Мои комнаты
			</h2>
			<p class="mt-2 text-xs text-secondary">
				Показаны комнаты этого устройства: список хранится локально в браузере и не
				переносится на другие устройства. Комнаты, открытые где-то ещё, можно найти по коду.
			</p>

			{#if roomsLoading}
				<p class="mt-4 flex items-center gap-2 text-sm text-secondary">
					<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
					Сверяем комнаты с сервером…
				</p>
			{:else if roomRows.length === 0}
				<p class="mt-4 rounded-input border border-dashed border-subtle bg-elevated px-4 py-6 text-center text-sm text-secondary">
					Пока пусто. Создайте комнату на главной или войдите по коду — она появится здесь.
				</p>
			{:else}
				<ul class="mt-4 flex flex-col gap-3">
					{#each roomRows as row (row.code)}
						<li class="flex items-center gap-3 rounded-input border border-subtle bg-elevated p-3">
							<div class="min-w-0 flex-1">
								<p class="truncate text-sm font-bold text-primary">
									{row.title}
									{#if row.missing}<span class="font-medium text-secondary">· комната не найдена</span>{/if}
								</p>
								<div class="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-secondary">
									<code class="mono rounded-pill bg-surface px-2 py-0.5 tracking-widest text-primary ring-1 ring-subtle">
										{row.code}
									</code>
									{#if row.status === 'lobby'}
										<span>лобби</span>
									{:else if row.status === 'drawn'}
										<span>жребий брошен</span>
									{/if}
									{#if row.participants !== null}
										<span>{pluralParticipants(row.participants)}</span>
									{/if}
								</div>
							</div>
							<div class="flex shrink-0 items-center gap-2">
								<a
									href="/r/{row.code}"
									class="inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-1.5 text-xs font-bold text-primary transition-colors duration-200 hover:border-accent"
								>
									Открыть
								</a>
								<button
									type="button"
									onclick={() => forgetRoom(row.code)}
									title="Убрать из списка этого устройства"
									aria-label="Убрать комнату {row.code} из списка"
									class="inline-flex h-7 w-7 items-center justify-center rounded-pill text-secondary transition-colors duration-200 hover:text-primary"
								>
									<X size={14} aria-hidden="true" />
								</button>
							</div>
						</li>
					{/each}
				</ul>
			{/if}
		</section>

		<!-- Permanent (room-independent) wishlist. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<div class="flex flex-wrap items-center justify-between gap-3">
				<h2 class="flex items-center gap-2 text-sm font-bold uppercase tracking-widest text-secondary">
					<Gift size={16} aria-hidden="true" />
					Мой вишлист
				</h2>
				<button
					type="button"
					onclick={() => {
						showWishlistForm = !showWishlistForm;
					}}
					class="inline-flex items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-xs font-bold text-on-accent"
				>
					{showWishlistForm ? 'Скрыть форму' : 'Добавить желание'}
				</button>
			</div>
			<!-- Honest caption (Stage 14 fix): the Santa's my-assignment query
			     selects ROOM-scoped items only, so the permanent list is a
			     personal pool — room wishes are added in the room editor. -->
			<p class="mt-2 text-xs leading-5 text-secondary">
				Постоянный вишлист — ваши идеи на все случаи. Тайный Санта видит пожелания,
				добавленные в редакторе комнаты, — скопируйте их туда из этого списка.
			</p>
			<WishlistEditor bind:showAddForm={showWishlistForm} />
		</section>

		<!-- Telegram binding (web users; Mini App users are auto-linked). -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="flex items-center gap-2 text-sm font-bold uppercase tracking-widest text-secondary">
				<Send size={16} aria-hidden="true" />
				Telegram
			</h2>

			{#if telegramLinked}
				<p class="mt-3 text-sm text-secondary">
					Аккаунт привязан к Telegram — уведомления и комнаты доступны в боте.
				</p>
			{:else}
				<p class="mt-3 text-sm text-secondary">
					Привяжите Telegram, чтобы получать уведомления в боте и не потерять комнаты.
				</p>
				{#if deepLink === null}
					<button
						type="button"
						onclick={() => void startLink()}
						disabled={linkBusy}
						class="mt-4 inline-flex items-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent disabled:opacity-50"
					>
						{#if linkBusy}
							<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
							Создаём ссылку…
						{:else}
							<KeyRound size={16} aria-hidden="true" />
							Привязать Telegram
						{/if}
					</button>
					{#if linkError}
						<p role="alert" class="mt-3 text-xs text-accent">{linkError}</p>
					{/if}
				{:else}
					<ol class="mt-4 list-decimal space-y-2 pl-5 text-sm leading-6 text-secondary">
						<li>
							Откройте бота и нажмите <strong class="text-primary">Start</strong>:
							<a href={deepLink} class="mono mt-1 block break-all text-xs text-primary underline underline-offset-4">
								{deepLink}
							</a>
						</li>
						<li>Команда привязки свяжет этот аккаунт с вашим Telegram автоматически.</li>
						<li>Ссылка действует {linkMinutes} минут{linkMinutes === 1 ? 'у' : ''} — потом создайте новую.</li>
					</ol>
					<div class="mt-4 flex flex-wrap gap-2">
						<a
							href={deepLink}
							class="inline-flex items-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent"
						>
							<Send size={16} aria-hidden="true" />
							Открыть бота
						</a>
						<button
							type="button"
							onclick={() => void copyDeepLink()}
							class="inline-flex items-center gap-2 rounded-btn border border-subtle bg-elevated px-4 py-2 text-sm font-bold text-primary"
						>
							{#if linkCopied}
								<Check size={16} class="text-success" aria-hidden="true" />
								Скопировано
							{:else}
								<Copy size={16} aria-hidden="true" />
								Скопировать ссылку
							{/if}
						</button>
						<button
							type="button"
							onclick={() => void refreshProfile()}
							class="inline-flex items-center gap-2 rounded-btn border border-subtle bg-elevated px-4 py-2 text-sm font-bold text-primary"
						>
							<BadgeCheck size={16} aria-hidden="true" />
							Я нажал Start — проверить
						</button>
					</div>
				{/if}
			{/if}
		</section>

		<!-- Browser Web Push. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="flex items-center gap-2 text-sm font-bold uppercase tracking-widest text-secondary">
				{#if pushSubscribed}
					<BellRing size={16} aria-hidden="true" />
				{:else}
					<Bell size={16} aria-hidden="true" />
				{/if}
				Уведомления браузера
			</h2>
			<p class="mt-3 text-sm text-secondary">
				{pushSubscribed
					? 'Уведомления включены — вы не пропустите жребий и напоминания о подарках.'
					: 'Напомним, когда брошен жребий и когда пора купить подарок — прямо в браузере.'}
			</p>

			{#if isIOS && !isStandalone}
				<!-- Soft iOS Safari hint: informative only, never blocks the flow. -->
				<p class="mt-3 flex items-start gap-2 rounded-input border border-gold/40 bg-gold/10 px-3 py-2 text-xs leading-5 text-primary">
					<Smartphone size={14} class="mt-0.5 shrink-0 text-gold" aria-hidden="true" />
					<span>
						На iPhone уведомления работают, если установить сайт как приложение:
						«Поделиться» → «На экран “Домой”», затем вернуться сюда.
					</span>
				</p>
			{/if}

			<div class="mt-4 flex flex-wrap items-center gap-3">
				{#if pushSubscribed}
					<span class="inline-flex items-center gap-1.5 rounded-pill bg-success/15 px-3 py-1 text-xs font-bold text-success ring-1 ring-success/40">
						<Check size={14} aria-hidden="true" />
						Включены
					</span>
				{:else if pushProbe === 'enabled'}
					<button
						type="button"
						onclick={() => void enablePush()}
						disabled={pushBusy}
						class="inline-flex items-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent disabled:opacity-50"
					>
						{#if pushBusy}
							<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
							Включаем…
						{:else}
							<Bell size={16} aria-hidden="true" />
							Включить уведомления
						{/if}
					</button>
				{:else if pushProbe === 'checking'}
					<span class="inline-flex items-center gap-2 text-xs text-secondary">
						<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
						Проверяем поддержку на сервере…
					</span>
				{:else}
					<!-- disabled (empty VAPID key) or unreachable — honest, non-blocking state. -->
					<button
						type="button"
						disabled
						title={pushProbe === 'unreachable' ? 'Не удалось связаться с сервером' : 'Сервер уведомлений ещё настраивается'}
						class="inline-flex cursor-not-allowed items-center gap-2 rounded-btn border border-subtle bg-elevated px-4 py-2 text-sm font-bold text-secondary opacity-60"
					>
						<Bell size={16} aria-hidden="true" />
						{pushProbe === 'unreachable' ? 'Недоступно сейчас' : 'Скоро'}
					</button>
				{/if}
			</div>
			{#if pushMessage}
				<p role="alert" class="mt-3 text-xs text-secondary">{pushMessage}</p>
			{/if}
		</section>
	{/if}
</div>
