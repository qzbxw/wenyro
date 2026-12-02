<script lang="ts">
	/**
	 * Wishlist editor — the ONE CRUD surface for wishes, shared by /me
	 * (global list) and the room lobby (Stage 14).
	 *
	 * Scope contract (mirrors backend/app/api/v1/wishlist.py):
	 * - No roomCode: items are the user's permanent list — GET /wishlist
	 *   returns exactly these (room_id NULL) and the editor loads them.
	 * - roomCode set: items are created scoped to that room
	 *   (POST /wishlist {room_code}) so the assigned Santa sees them via
	 *   GET /rooms/{code}/my-assignment, and since Stage 16A the editor
	 *   loads them back with GET /wishlist?room_code=… (the caller's own
	 *   items in that room, same serializer; 404 room_not_found /
	 *   not_a_participant when the room is gone or access changed).
	 *
	 * URL paste → debounced POST /wishlist/parse-url → prefilled form
	 * (parsed:false is a SOFT failure — the user just fills fields by
	 * hand). Photos: POST /wishlist/upload-image (413/415 → clear errors).
	 */

	import { api, ApiError, type WishlistItem } from '$lib/api';
	import { formatRub } from '$lib/format';
	import { hapticNotification, hapticSelect } from '$lib/telegram';
	import {
		Check,
		ExternalLink,
		Image as ImageIcon,
		LoaderCircle,
		Pencil,
		Trash2,
		Upload,
		X
	} from 'lucide-svelte';

	type Props = {
		/** Room scope — see the component docblock. */
		roomCode?: string;
		/** Room mode: the room card's wishlist_filled for MY row. */
		filled?: boolean;
		/** Room mode: lets the parent refresh its participant row badge. */
		onItemsChange?: (filled: boolean) => void;
		/**
		 * Two-way: the parent's «Добавить» header button toggles it; the
		 * editor closes it after a successful add.
		 */
		showAddForm?: boolean;
	};

	let { roomCode, filled = false, onItemsChange, showAddForm = $bindable(false) }: Props = $props();

	const UPLOAD_LIMIT_BYTES = 5 * 1024 * 1024; // wishlist.py MAX_UPLOAD_BYTES
	const isRoomMode = $derived(roomCode !== undefined);

	let wishlist = $state<WishlistItem[]>([]);
	let wishlistLoading = $state(false);
	let wishlistError = $state<string | null>(null);

	let addTitle = $state('');
	let addUrl = $state('');
	let addPriceRaw = $state('');
	let addComment = $state('');
	let addImageUrl = $state<string | null>(null);
	let adding = $state(false);
	let addError = $state<string | null>(null);

	let parsing = $state(false);
	let parseNote = $state<string | null>(null);
	/** URL already sent to parse-url — the autoparse fires once per value. */
	let lastParsedUrl = $state('');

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

	$effect(() => {
		// Both scopes have a list endpoint now (Stage 16A added room_code):
		// global on /me, room-scoped in the room editor.
		void loadWishlist();
	});

	// Closing the form clears its draft (mirrors the old /me toggle behavior).
	$effect(() => {
		if (!showAddForm) resetAddForm();
	});

	// Debounced URL autoparse (Stage 14 brief): once the pasted URL settles
	// for 800ms and parses as http(s), fire parse-url automatically. Every
	// re-keystroke restarts the timer; one URL is parsed at most once.
	$effect(() => {
		const url = addUrl.trim();
		if (url === '' || url === lastParsedUrl) return;
		try {
			const parsed = new URL(url);
			if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return;
		} catch {
			return; // still typing — wait for the paste to settle
		}
		const timer = setTimeout(() => {
			lastParsedUrl = url;
			void runParse(url);
		}, 800);
		return () => clearTimeout(timer);
	});

	function reportFilled(): void {
		if (isRoomMode) onItemsChange?.(wishlist.length > 0);
	}

	// --- load (global or room scope) ------------------------------------------------

	async function loadWishlist(): Promise<void> {
		wishlistLoading = true;
		wishlistError = null;
		try {
			wishlist = (await api.wishlist.list(isRoomMode && roomCode !== undefined ? roomCode : undefined)).items;
		} catch (err) {
			wishlistError =
				err instanceof ApiError && err.status === 404
					? 'Комната недоступна для вашего профиля — обновите страницу комнаты.'
					: 'Не удалось загрузить вишлист — сервис недоступен или произошла ошибка.';
		} finally {
			wishlistLoading = false;
		}
	}

	// --- add form ------------------------------------------------------------------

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
	async function runParse(url: string): Promise<void> {
		parseNote = null;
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

	/** Manual re-parse button (the debounce only fires on NEW urls). */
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
		lastParsedUrl = url;
		await runParse(url);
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
		const price = priceText === '' ? undefined : Number.parseInt(priceText, 10);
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
				comment: addComment.trim() === '' ? undefined : addComment.trim(),
				// Room scope: the Santa's my-assignment query selects exactly
				// items with room_id == room.id, so room wishes MUST carry it.
				room_code: isRoomMode && roomCode !== undefined ? roomCode : undefined
			});
			wishlist = [...wishlist, item];
			reportFilled();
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

	// --- edit / delete ---------------------------------------------------------------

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
		const price = priceText === '' ? null : Number.parseInt(priceText, 10);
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
			reportFilled();
			hapticNotification('success');
		} catch {
			wishlistError = 'Не удалось удалить позицию — сервис недоступен, попробуйте ещё раз.';
			hapticNotification('error');
		}
	}
</script>

{#if showAddForm}
	<form onsubmit={addItem} class="mt-4 flex flex-col gap-4 rounded-input border border-subtle bg-elevated p-4" novalidate>
		<div class="flex flex-col gap-2">
			<label for="add-url-{roomCode ?? 'me'}" class="text-xs font-bold text-secondary">Ссылка на товар (необязательно)</label>
			<div class="flex gap-2">
				<input
					id="add-url-{roomCode ?? 'me'}"
					bind:value={addUrl}
					maxlength="1024"
					placeholder="https://www.ozon.ru/product/…"
					class="min-w-0 flex-1 rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:text-secondary"
				/>
				<button
					type="button"
					onclick={() => void parseUrl()}
					disabled={parsing}
					title="Разобрать страницу по ссылке"
					class="inline-flex shrink-0 items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-2 text-xs font-bold text-primary disabled:opacity-50"
				>
					{#if parsing}
						<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
					{/if}
					Разобрать
				</button>
			</div>
			<p class="text-xs text-secondary">
				{#if parsing}
					Разбираем страницу…
				{:else}
					Вставьте ссылку — поля заполнятся автоматически.
				{/if}
			</p>
			{#if parseNote}
				<p class="text-xs text-secondary">{parseNote}</p>
			{/if}
		</div>

		<div class="flex flex-col gap-2">
			<label for="add-title-{roomCode ?? 'me'}" class="text-xs font-bold text-secondary">Название</label>
			<input
				id="add-title-{roomCode ?? 'me'}"
				bind:value={addTitle}
				maxlength="200"
				placeholder="Например: беспроводные наушники"
				class="w-full rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:text-secondary"
			/>
		</div>

		<div class="flex flex-col gap-2">
			<label for="add-price-{roomCode ?? 'me'}" class="text-xs font-bold text-secondary">Цена, ₽ (необязательно)</label>
			<input
				id="add-price-{roomCode ?? 'me'}"
				bind:value={addPriceRaw}
				inputmode="numeric"
				pattern="[0-9]*"
				placeholder="3000"
				class="mono w-full rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
			/>
		</div>

		<div class="flex flex-col gap-2">
			<label for="add-comment-{roomCode ?? 'me'}" class="text-xs font-bold text-secondary">Комментарий (необязательно)</label>
			<input
				id="add-comment-{roomCode ?? 'me'}"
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
	<div class="mt-4 flex items-center gap-3 rounded-input border border-dashed border-subtle bg-elevated px-4 py-4">
		<img
			src="/mascot/wenyro-fox-64.png"
			alt=""
			class="h-10 w-10 shrink-0 rounded-pill ring-1 ring-subtle"
		/>
		<p class="text-sm leading-5 text-secondary">
			{#if isRoomMode}
				{#if filled}
					Ваши пожелания уже сохранены — Тайный Санта их видит. Добавьте ещё, если что-то забылось.
				{:else}
					Шепни, что хочешь — Санта не умеет читать мысли. Добавьте первое — по ссылке или вручную.
				{/if}
			{:else}
				Вишлист пуст. Добавьте первое желание — вручную или по ссылке на товар.
			{/if}
		</p>
	</div>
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
