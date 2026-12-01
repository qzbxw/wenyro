<script lang="ts">
	import { api, ApiError, type RoomStatus, type WishlistItem } from '$lib/api';
	import { BOT_USERNAME } from '$lib/config';
	import { formatRub } from '$lib/format';
	import { myRooms } from '$lib/myRooms.svelte';
	import { subscribeToPush } from '$lib/push';
	import { auth } from '$lib/stores/auth.svelte';
	import { hapticNotification, hapticSelect } from '$lib/telegram';
	import { untrack } from 'svelte';
	import {
		BadgeCheck,
		Bell,
		BellRing,
		Check,
		Copy,
		ExternalLink,
		Gift,
		Image as ImageIcon,
		Info,
		KeyRound,
		LoaderCircle,
		LogIn,
		LogOut,
		Pencil,
		Send,
		Sparkles,
		Smartphone,
		Trash2,
		Upload,
		Users,
		X
	} from 'lucide-svelte';

	const UPLOAD_LIMIT_BYTES = 5 * 1024 * 1024; // wishlist.py MAX_UPLOAD_BYTES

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

	// --- wishlist ---------------------------------------------------------------
	let wishlist = $state<WishlistItem[]>([]);
	let wishlistLoading = $state(false);
	let wishlistError = $state<string | null>(null);

	let showAddForm = $state(false);
	let addTitle = $state('');
	let addUrl = $state('');
	let addPriceRaw = $state('');
	let addComment = $state('');
	let addImageUrl = $state<string | null>(null);
	let adding = $state(false);
	let addError = $state<string | null>(null);

	let parsing = $state(false);
	let parseNote = $state<string | null>(null);

	let uploading = $state(false);
	let uploadError = $state<string | null>(null);

	let editingId = $state<string | null>(null);
	let editTitle = $state('');
	let editUrl = $state('');
	let editPriceRaw = $state('');
	let editComment = $state('');
	let editSaving = $state(false);
	let editError = $state<string | null>(null);

	let confirmDeleteId = $state<string | null>(null);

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
			void loadWishlist();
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

	// --- wishlist ---------------------------------------------------------------------

	async function loadWishlist(): Promise<void> {
		wishlistLoading = true;
		wishlistError = null;
		try {
			wishlist = (await api.wishlist.list()).items;
		} catch {
			wishlistError = 'Не удалось загрузить вишлист — сервис недоступен или произошла ошибка.';
		} finally {
			wishlistLoading = false;
		}
	}

	function resetAddForm(): void {
		addTitle = '';
		addUrl = '';
		addPriceRaw = '';
		addComment = '';
		addImageUrl = null;
		addError = null;
		parseNote = null;
		uploadError = null;
	}

	/** parse-url may legitimately fail (soft 200) — then the user just fills manually. */
	async function parseUrl(): Promise<void> {
		const url = addUrl.trim();
		parseNote = null;
		if (url === '') {
			parseNote = 'Сначала вставьте ссылку на товар.';
			return;
		}
		try {
			new URL(url);
		} catch {
			parseNote = 'Это не похоже на ссылку — проверьте адрес (должен начинаться с http:// или https://).';
			return;
		}
		parsing = true;
		try {
			const response = await api.wishlist.parseUrl(url);
			if (response.parsed) {
				if (response.title) addTitle = response.title;
				if (response.price_rub !== null && response.price_rub !== undefined) {
					addPriceRaw = String(response.price_rub);
				}
				if (response.image_url) addImageUrl = response.image_url;
				if (response.description) addComment = response.description.slice(0, 300);
				parseNote = 'Страница разобрана — проверьте поля и добавьте в вишлист.';
			} else {
				parseNote = `Не удалось разобрать страницу (${response.reason ?? 'страница недоступна'}) — заполните поля вручную.`;
			}
		} catch {
			parseNote = 'Сервис недоступен — заполните поля вручную.';
		} finally {
			parsing = false;
		}
	}

	async function pickPhoto(event: Event): Promise<void> {
		const input = event.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = ''; // allow re-picking the same file
		if (file === undefined) return;
		if (file.size > UPLOAD_LIMIT_BYTES) {
			uploadError = 'Файл больше 5 МБ — выберите фото поменьше или сожмите его.';
			hapticNotification('error');
			return;
		}
		uploading = true;
		uploadError = null;
		try {
			const { url } = await api.wishlist.uploadImage(file);
			addImageUrl = url;
		} catch (err) {
			if (err instanceof ApiError && err.status === 413) {
				uploadError = 'Файл больше 5 МБ — выберите фото поменьше или сожмите его.';
			} else if (err instanceof ApiError && err.status === 415) {
				uploadError = 'Это не изображение или неподдерживаемый формат (нужен JPG, PNG или WebP).';
			} else {
				uploadError = 'Не удалось загрузить фото — попробуйте ещё раз.';
			}
			hapticNotification('error');
		} finally {
			uploading = false;
		}
	}

	async function addItem(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		if (adding) return;
		const title = addTitle.trim();
		const url = addUrl.trim();
		if (title === '' && url === '') {
			addError = 'Нужно хотя бы название или ссылка.';
			return;
		}
		const priceText = addPriceRaw.trim();
		const price =
			priceText === ''
				? undefined
				: Number.parseInt(priceText, 10);
		if (price !== undefined && (!Number.isFinite(price) || price < 0 || String(price) !== priceText)) {
			addError = 'Цена — целое число в рублях (или оставьте поле пустым).';
			return;
		}
		adding = true;
		addError = null;
		try {
			const item = await api.wishlist.create({
				title: title === '' ? undefined : title,
				url: url === '' ? undefined : url,
				price_rub: price,
				image_url: addImageUrl ?? undefined,
				comment: addComment.trim() === '' ? undefined : addComment.trim()
			});
			wishlist = [...wishlist, item];
			resetAddForm();
			showAddForm = false;
			hapticNotification('success');
		} catch (err) {
			addError =
				err instanceof ApiError && err.status === 422
					? 'Проверьте поля: название до 200 символов, ссылка должна начинаться с http(s).'
					: 'Не удалось добавить — сервис недоступен, попробуйте ещё раз.';
			hapticNotification('error');
		} finally {
			adding = false;
		}
	}

	function startEdit(item: WishlistItem): void {
		editingId = item.item_id;
		editTitle = item.title;
		editUrl = item.url ?? '';
		editPriceRaw = item.price_rub === null ? '' : String(item.price_rub);
		editComment = item.comment ?? '';
		editError = null;
		hapticSelect();
	}

	async function saveEdit(item: WishlistItem): Promise<void> {
		if (editSaving) return;
		const title = editTitle.trim();
		if (title === '') {
			editError = 'Название не может быть пустым.';
			return;
		}
		const priceText = editPriceRaw.trim();
		const price =
			priceText === ''
				? null
				: Number.parseInt(priceText, 10);
		if (price !== null && (!Number.isFinite(price) || price < 0 || String(price) !== priceText)) {
			editError = 'Цена — целое число в рублях (или оставьте поле пустым).';
			return;
		}
		editSaving = true;
		editError = null;
		try {
			const updated = await api.wishlist.patch(item.item_id, {
				title,
				url: editUrl.trim() === '' ? null : editUrl.trim(),
				price_rub: price,
				comment: editComment.trim() === '' ? null : editComment.trim()
			});
			wishlist = wishlist.map((entry) => (entry.item_id === item.item_id ? updated : entry));
			editingId = null;
			hapticNotification('success');
		} catch (err) {
			editError =
				err instanceof ApiError && err.status === 422
					? 'Проверьте поля: название до 200 символов, ссылка должна начинаться с http(s).'
					: 'Не удалось сохранить — сервис недоступен, попробуйте ещё раз.';
			hapticNotification('error');
		} finally {
			editSaving = false;
		}
	}

	async function deleteItem(item: WishlistItem): Promise<void> {
		if (confirmDeleteId !== item.item_id) {
			// Two-step confirm, no browser dialog.
			confirmDeleteId = item.item_id;
			hapticSelect();
			return;
		}
		confirmDeleteId = null;
		try {
			await api.wishlist.delete(item.item_id);
			wishlist = wishlist.filter((entry) => entry.item_id !== item.item_id);
			hapticNotification('success');
		} catch {
			wishlistError = 'Не удалось удалить позицию — сервис недоступен, попробуйте ещё раз.';
			hapticNotification('error');
		}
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
						showAddForm = !showAddForm;
						if (!showAddForm) resetAddForm();
					}}
					class="inline-flex items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-xs font-bold text-on-accent"
				>
					{showAddForm ? 'Скрыть форму' : 'Добавить желание'}
				</button>
			</div>
			<p class="mt-2 text-xs text-secondary">
				Постоянный вишлист — эти вещи видит ваш Тайный Санта в каждой комнате.
			</p>

			{#if showAddForm}
				<form onsubmit={addItem} class="mt-4 flex flex-col gap-4 rounded-input border border-subtle bg-elevated p-4" novalidate>
					<div class="flex flex-col gap-2">
						<label for="add-url" class="text-xs font-bold text-secondary">Ссылка на товар (необязательно)</label>
						<div class="flex gap-2">
							<input
								id="add-url"
								bind:value={addUrl}
								maxlength="1024"
								placeholder="https://www.ozon.ru/product/…"
								class="min-w-0 flex-1 rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:text-secondary"
							/>
							<button
								type="button"
								onclick={() => void parseUrl()}
								disabled={parsing}
								class="inline-flex shrink-0 items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-2 text-xs font-bold text-primary disabled:opacity-50"
							>
								{#if parsing}
									<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
								{:else}
									<Sparkles size={14} class="text-gold" aria-hidden="true" />
								{/if}
								Разобрать
							</button>
						</div>
						{#if parseNote}
							<p class="text-xs text-secondary">{parseNote}</p>
						{/if}
					</div>

					<div class="flex flex-col gap-2">
						<label for="add-title" class="text-xs font-bold text-secondary">Название</label>
						<input
							id="add-title"
							bind:value={addTitle}
							maxlength="200"
							placeholder="Например: беспроводные наушники"
							class="w-full rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:text-secondary"
						/>
					</div>

					<div class="flex flex-col gap-2">
						<label for="add-price" class="text-xs font-bold text-secondary">Цена, ₽ (необязательно)</label>
						<input
							id="add-price"
							bind:value={addPriceRaw}
							inputmode="numeric"
							pattern="[0-9]*"
							placeholder="3000"
							class="mono w-full rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
						/>
					</div>

					<div class="flex flex-col gap-2">
						<label for="add-comment" class="text-xs font-bold text-secondary">Комментарий (необязательно)</label>
						<input
							id="add-comment"
							bind:value={addComment}
							placeholder="Размер M, цвет — тёмный"
							class="w-full rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:text-secondary"
						/>
					</div>

					<div class="flex flex-wrap items-center gap-3">
						<label
							class="inline-flex cursor-pointer items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-1.5 text-xs font-bold text-primary transition-colors duration-200 hover:border-accent"
						>
							{#if uploading}
								<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
								Загружаем…
							{:else}
								<Upload size={14} aria-hidden="true" />
								{addImageUrl ? 'Заменить фото' : 'Фото (до 5 МБ)'}
							{/if}
							<input
								type="file"
								accept="image/*"
								class="sr-only"
								onchange={(event) => void pickPhoto(event)}
							/>
						</label>
						{#if addImageUrl}
							<img src={addImageUrl} alt="Предпросмотр фото желания" class="h-12 w-12 rounded-input object-cover ring-1 ring-subtle" />
							<button
								type="button"
								onclick={() => (addImageUrl = null)}
								class="inline-flex items-center gap-1 text-xs text-secondary underline underline-offset-4 hover:text-primary"
							>
								Убрать фото
							</button>
						{/if}
					</div>
					{#if uploadError}
						<p role="alert" class="text-xs text-accent">{uploadError}</p>
					{/if}

					{#if addError}
						<p role="alert" class="rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
							{addError}
						</p>
					{/if}

					<button
						type="submit"
						disabled={adding}
						class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent disabled:opacity-50"
					>
						{#if adding}
							<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
							Добавляем…
						{:else}
							Добавить в вишлист
						{/if}
					</button>
				</form>
			{/if}

			{#if wishlistLoading}
				<p class="mt-4 flex items-center gap-2 text-sm text-secondary">
					<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
					Загружаем вишлист…
				</p>
			{:else if wishlistError}
				<p role="alert" class="mt-4 rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
					{wishlistError}
				</p>
				<button
					type="button"
					onclick={() => void loadWishlist()}
					class="mt-3 inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-elevated px-3 py-1.5 text-xs font-bold text-primary"
				>
					Повторить
				</button>
			{:else if wishlist.length === 0}
				<p class="mt-4 rounded-input border border-dashed border-subtle bg-elevated px-4 py-6 text-center text-sm text-secondary">
					Вишлист пуст. Добавьте первое желание — вручную или по ссылке на товар.
				</p>
			{:else}
				<ul class="mt-4 flex flex-col gap-3">
					{#each wishlist as item (item.item_id)}
						<li class="flex gap-3 rounded-input border border-subtle bg-elevated p-3">
							{#if item.image_url}
								<img src={item.image_url} alt="" class="h-14 w-14 shrink-0 rounded-input object-cover" />
							{:else}
								<span class="flex h-14 w-14 shrink-0 items-center justify-center rounded-input bg-surface text-secondary ring-1 ring-subtle">
									<ImageIcon size={20} aria-hidden="true" />
								</span>
							{/if}

							{#if editingId === item.item_id}
								<form class="flex min-w-0 flex-1 flex-col gap-2" onsubmit={(event) => { event.preventDefault(); void saveEdit(item); }} novalidate>
									<label class="sr-only" for="edit-title-{item.item_id}">Название</label>
									<input
										id="edit-title-{item.item_id}"
										bind:value={editTitle}
										maxlength="200"
										class="w-full rounded-input border border-subtle bg-surface px-3 py-1.5 text-sm text-primary"
									/>
									<label class="sr-only" for="edit-url-{item.item_id}">Ссылка</label>
									<input
										id="edit-url-{item.item_id}"
										bind:value={editUrl}
										maxlength="1024"
										placeholder="Ссылка (необязательно)"
										class="w-full rounded-input border border-subtle bg-surface px-3 py-1.5 text-xs text-primary placeholder:text-secondary"
									/>
									<div class="flex gap-2">
										<label class="sr-only" for="edit-price-{item.item_id}">Цена</label>
										<input
											id="edit-price-{item.item_id}"
											bind:value={editPriceRaw}
											inputmode="numeric"
											placeholder="Цена, ₽"
											class="mono min-w-0 flex-1 rounded-input border border-subtle bg-surface px-3 py-1.5 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
										/>
										<button
											type="submit"
											disabled={editSaving}
											class="inline-flex shrink-0 items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-xs font-bold text-on-accent disabled:opacity-50"
										>
											{#if editSaving}
												<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
											{:else}
												<Check size={14} aria-hidden="true" />
											{/if}
											Сохранить
										</button>
										<button
											type="button"
											onclick={() => (editingId = null)}
											class="inline-flex shrink-0 items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-1.5 text-xs font-bold text-primary"
										>
											<X size={14} aria-hidden="true" />
											Отмена
										</button>
									</div>
									<label class="sr-only" for="edit-comment-{item.item_id}">Комментарий</label>
									<input
										id="edit-comment-{item.item_id}"
										bind:value={editComment}
										placeholder="Комментарий (необязательно)"
										class="w-full rounded-input border border-subtle bg-surface px-3 py-1.5 text-xs text-primary placeholder:text-secondary"
									/>
									{#if editError}
										<p role="alert" class="text-xs text-accent">{editError}</p>
									{/if}
								</form>
							{:else}
								<div class="min-w-0 flex-1">
									<p class="truncate text-sm font-bold text-primary">{item.title}</p>
									<div class="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-secondary">
										{#if item.price_rub !== null}
											<span class="mono font-semibold">{formatRub(item.price_rub)}</span>
										{/if}
										{#if item.url}
											<a
												href={item.url}
												target="_blank"
												rel="noopener noreferrer"
												class="inline-flex items-center gap-1 underline underline-offset-2 hover:text-primary"
											>
												ссылка
												<ExternalLink size={12} aria-hidden="true" />
											</a>
										{/if}
									</div>
									{#if item.comment}
										<p class="mt-1 truncate text-xs text-secondary">{item.comment}</p>
									{/if}
								</div>
								<div class="flex shrink-0 flex-col items-end gap-1">
									<button
										type="button"
										onclick={() => startEdit(item)}
										aria-label="Изменить: {item.title}"
										class="inline-flex h-7 w-7 items-center justify-center rounded-pill text-secondary transition-colors duration-200 hover:text-primary"
									>
										<Pencil size={14} aria-hidden="true" />
									</button>
									<button
										type="button"
										onclick={() => void deleteItem(item)}
										aria-label="Удалить: {item.title}"
										class="inline-flex items-center gap-1 rounded-pill px-1.5 py-1 text-xs transition-colors duration-200 {confirmDeleteId === item.item_id ? 'text-accent' : 'text-secondary'} hover:text-primary"
									>
										{#if confirmDeleteId === item.item_id}
											Точно?
										{/if}
										<Trash2 size={14} aria-hidden="true" />
									</button>
								</div>
							{/if}
						</li>
					{/each}
				</ul>
			{/if}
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
