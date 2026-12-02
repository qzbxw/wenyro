<script lang="ts">
	/**
	 * Room screen /r/[code] — Stage 14.
	 *
	 * Load: GET /rooms/{code} — anonymous tier renders the compact public
	 * card (join CTA), participant tier renders the lobby/reveal. The tier
	 * flips with the auth token, so the room reloads whenever the auth
	 * identity settles or changes.
	 *
	 * Organizer evidence: the extended room card carries NO organizer_id
	 * (rooms.py ships exactly draw_mode/my_participant_id/participants/
	 * my_assignment_hint — verified), so the panel's visibility is
	 * resolved with the organizer-gated validate-draw probe: 403
	 * not_organizer → not the organizer; anything else (200/409/422) →
	 * organizer. In the lobby the probe doubles as the live validator;
	 * in drawn rooms it only runs when no device-local evidence exists.
	 *
	 * ACL (owner rule): director-matrix is requested ONLY in director
	 * mode with organizer evidence — in honest mode the frontend never
	 * asks (the backend would 403 for everyone), in cupid mode it is
	 * director-only by design (403 matrix_is_director_only).
	 *
	 * Mode: draw_mode is set at POST /rooms and has NO PATCH route
	 * (rooms.py) — the organizer panel shows it as a badge, never a
	 * selector.
	 */

	import { page } from '$app/state';
	import {
		api,
		ApiError,
		type DirectorMatrix,
		type DrawMode,
		type GiftStatus,
		type MyAssignment,
		type PlanCode,
		type RoomDetail
	} from '$lib/api';
	import { drawErrorMessage } from '$lib/drawErrors';
	import { formatRub } from '$lib/format';
	import { myRooms } from '$lib/myRooms.svelte';
	import { PLANS } from '$lib/plans';
	import { auth } from '$lib/stores/auth.svelte';
	import {
		hapticImpact,
		hapticNotification,
		hapticSelect,
		openTelegramLink
	} from '$lib/telegram';
	import { untrack } from 'svelte';
	import AiConciergeModal from '$lib/components/AiConciergeModal.svelte';
	import ChatDrawer from '$lib/components/ChatDrawer.svelte';
	import CupidMatrix from '$lib/components/CupidMatrix.svelte';
	import GiftCard from '$lib/components/GiftCard.svelte';
	import UpgradeModal from '$lib/components/UpgradeModal.svelte';
	import WishlistEditor from '$lib/components/WishlistEditor.svelte';
	import {
		ArrowRight,
		BadgeCheck,
		Copy,
		EyeOff,
		LoaderCircle,
		LogIn,
		RotateCw,
		Share2
	} from 'lucide-svelte';

	const code = $derived(page.params.code ?? '');

	const MODE_LABELS: Record<DrawMode, string> = {
		honest: 'Честный',
		cupid: 'Купидон',
		director: 'Офис'
	};

	const STATUS_LABELS: Record<GiftStatus, string> = {
		pending: 'выбирает подарок',
		bought: 'купил подарок',
		gifted: 'подарок вручён'
	};

	type ValidationKind = 'checking' | 'valid' | 'invalid' | 'unknown';
	type MatrixState = 'idle' | 'loading' | 'ready' | 'hidden' | 'error';
	type AssignmentState = 'idle' | 'loading' | 'ready' | 'not_ready' | 'error';

	/** Correct Russian plural forms for the participants counter. */
	function pluralParticipants(count: number): string {
		const mod10 = count % 10;
		const mod100 = count % 100;
		if (mod10 === 1 && mod100 !== 11) return `${count} участник`;
		if (mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20)) return `${count} участника`;
		return `${count} участников`;
	}

	// --- room state -----------------------------------------------------------
	let room = $state<RoomDetail | null>(null);
	let roomError = $state<'not_found' | 'auth' | 'unreachable' | null>(null);
	let loading = $state(false);
	/** Stale-response guard: only the newest load may apply its result. */
	let loadSeq = 0;

	// --- join (anonymous/non-participant) --------------------------------------
	let joining = $state(false);
	let joinError = $state<string | null>(null);
	let needsAuth = $state(false);
	let guestName = $state('');
	let guestBusy = $state(false);

	// --- organizer state ---------------------------------------------------------
	let organizer = $state<boolean | null>(null);
	let validation = $state<{ kind: ValidationKind; message: string | null }>({
		kind: 'unknown',
		message: null
	});
	let drawing = $state(false);
	let drawError = $state<string | null>(null);

	// --- reveal -------------------------------------------------------------------
	let assignment = $state<MyAssignment | null>(null);
	let assignmentState = $state<AssignmentState>('idle');
	let boxOpen = $state(false);
	let revealed = $state(false);
	let revealTimer: ReturnType<typeof setTimeout> | null = null;
	const reducedMotion =
		typeof window !== 'undefined' &&
		window.matchMedia('(prefers-reduced-motion: reduce)').matches;

	// --- director matrix ------------------------------------------------------------
	let directorMatrix = $state<DirectorMatrix | null>(null);
	let matrixState = $state<MatrixState>('idle');

	// --- overlays ----------------------------------------------------------------------
	let upgrade = $state<{ open: boolean; highlight: PlanCode | null; feature: string | null }>({
		open: false,
		highlight: null,
		feature: null
	});
	let aiOpen = $state(false);
	let showRoomWishlistForm = $state(false);

	// --- toast ----------------------------------------------------------------------------
	let toast = $state<string | null>(null);
	let toastTimer: ReturnType<typeof setTimeout> | null = null;

	const isParticipant = $derived(room?.my_participant_id !== undefined);
	const myCard = $derived(
		room?.participants?.find((p) => p.participant_id === room?.my_participant_id) ?? null
	);
	const showMatrix = $derived(
		isParticipant &&
			room?.draw_mode === 'director' &&
			room?.status === 'drawn' &&
			(matrixState === 'loading' || matrixState === 'ready' || matrixState === 'error')
	);
	const aiPrefill = $derived(assignment !== null ? buildAiProfile(assignment) : undefined);

	function buildAiProfile(data: MyAssignment): string {
		const wishes = data.receiver.wishlist
			.map((wish) => wish.title)
			.filter((title): title is string => title !== null)
			.slice(0, 5)
			.join(', ');
		const base = `${data.receiver.display_name}${wishes ? `. Вишлист: ${wishes}` : ''}`;
		return base.slice(0, 2000);
	}

	function showToast(message: string): void {
		toast = message;
		if (toastTimer !== null) clearTimeout(toastTimer);
		toastTimer = setTimeout(() => (toast = null), 2600);
	}

	const nameOf = (id: string): string | null =>
		room?.participants?.find((p) => p.participant_id === id)?.display_name ?? null;

	// Room (re)load: runs once per settled auth identity.
	$effect(() => {
		if (auth.phase !== 'ready') return;
		if (auth.user !== null) void auth.user.id; // track identity flips
		untrack(() => void loadRoom());
	});

	// --- recovery link (?rk=...) — Stage 17 -----------------------------------------
	// One-shot per page life: redeem, then scrub the parameter from the URL so
	// a refresh/share can never replay it. Errors are silent by design.

	let rkHandled = false;
	let recoveryNote = $state<string | null>(null);
	let recoveryUrl = $state<string | null>(null);
	let recoveryBusy = $state(false);

	$effect(() => {
		if (rkHandled) return;
		const rk = page.url.searchParams.get('rk');
		rkHandled = true;
		if (!rk) return;
		history.replaceState(history.state, '', page.url.pathname);
		untrack(() => {
			void (async () => {
				try {
					const { token } = await api.auth.redeemRecovery(rk);
					await auth.restore(token);
				} catch {
					// invalid/expired token: silently continue as-is
				}
			})();
		});
	});

	async function copyRecoveryLink(): Promise<void> {
		if (recoveryBusy) return;
		recoveryBusy = true;
		recoveryNote = null;
		try {
			const { url } = await api.auth.recoveryLink(code);
			recoveryUrl = url;
			try {
				await navigator.clipboard.writeText(url);
				recoveryNote = 'Ссылка скопирована — она откроет эту комнату и вернёт твою сессию на любом устройстве';
			} catch {
				// Clipboard blocked: keep the URL on screen for a manual copy.
				recoveryNote = 'Не удалось скопировать автоматически — выделите и скопируйте ссылку вручную';
			}
		} catch {
			recoveryNote = 'Не удалось создать ссылку — сервис недоступен, попробуйте ещё раз.';
		} finally {
			recoveryBusy = false;
		}
	}

	$effect(() => {
		return () => {
			if (revealTimer !== null) clearTimeout(revealTimer);
			if (toastTimer !== null) clearTimeout(toastTimer);
		};
	});

	// --- room load + per-tier orchestration -------------------------------------------

	async function loadRoom(): Promise<void> {
		const seq = ++loadSeq;
		const previous = room;
		loading = true;
		roomError = null;
		let detail: RoomDetail;
		try {
			detail = await api.rooms.get(code);
		} catch (err) {
			if (room !== null && !(err instanceof ApiError && err.status === 404)) {
				// Refetch failure: keep the loaded view (session wishlist edits
				// survive); a toast says the refresh failed. 404 still wins —
				// the room is genuinely gone.
				showToast('Не удалось обновить комнату — показаны данные последней загрузки');
				loading = false;
				return;
			}
			if (err instanceof ApiError) {
				roomError =
					err.status === 404 ? 'not_found' : err.status === 401 ? 'auth' : 'unreachable';
			} else {
				roomError = 'unreachable';
			}
			room = null;
			loading = false;
			return;
		}
		if (seq !== loadSeq) return; // superseded by a newer load
		room = detail;
		loading = false;
		if (detail.status !== previous?.status) {
			// New phase of the room → the reveal ceremony starts over.
			boxOpen = false;
			revealed = false;
		}
		assignment = null;
		assignmentState = 'idle';
		directorMatrix = null;
		matrixState = 'idle';
		organizer = null;
		drawError = null;
		if (detail.my_participant_id === undefined) return;
		if (detail.status === 'lobby') {
			void probeLobby();
		} else {
			void loadAssignment();
			void maybeLoadMatrix();
		}
	}

	/**
	 * Lobby probe: one POST validate-draw decides BOTH questions —
	 * organizer evidence (403 not_organizer vs anything else) and the
	 * live validation state the panel needs anyway.
	 */
	async function probeLobby(): Promise<void> {
		validation = { kind: 'checking', message: null };
		try {
			await api.rooms.validateDraw(code);
			organizer = true;
			validation = { kind: 'valid', message: null };
		} catch (err) {
			if (err instanceof ApiError && err.status === 403 && err.detail === 'not_organizer') {
				organizer = false;
				return;
			}
			organizer = true;
			if (err instanceof ApiError && err.status === 422) {
				validation = { kind: 'invalid', message: drawErrorMessage(err, nameOf) };
			} else if (err instanceof ApiError && err.status === 409 && err.detail === 'room_not_in_lobby') {
				// A draw just landed elsewhere — sync to the drawn view.
				validation = { kind: 'unknown', message: null };
				void loadRoom();
			} else {
				validation = { kind: 'unknown', message: null };
			}
		}
	}

	/** Live validator: re-run by CupidMatrix after every constraint change. */
	async function runValidation(): Promise<void> {
		validation = { kind: 'checking', message: null };
		try {
			await api.rooms.validateDraw(code);
			validation = { kind: 'valid', message: null };
		} catch (err) {
			if (err instanceof ApiError && err.status === 422) {
				validation = { kind: 'invalid', message: drawErrorMessage(err, nameOf) };
			} else if (err instanceof ApiError && err.status === 409 && err.detail === 'room_not_in_lobby') {
				void loadRoom();
			} else {
				validation = { kind: 'unknown', message: null };
			}
		}
	}

	/**
	 * Organizer-only probe for already-drawn rooms (validate-draw passes
	 * the organizer gate BEFORE the status check, so 409 room_not_in_lobby
	 * still proves organizer-hood). null = network gave no answer.
	 */
	async function probeOrganizer(): Promise<boolean | null> {
		try {
			await api.rooms.validateDraw(code);
			return true;
		} catch (err) {
			if (err instanceof ApiError && err.status === 403 && err.detail === 'not_organizer') {
				return false;
			}
			if (err instanceof ApiError && (err.status === 409 || err.status === 422)) {
				// The organizer gate passed BEFORE the status/solver checks.
				return true;
			}
			return null; // 401/network — no answer this round
		}
	}

	// --- director matrix (ACL-guarded) ---------------------------------------------

	async function maybeLoadMatrix(): Promise<void> {
		// Owner ACL rule: honest → never request (403 for everyone, even
		// the organizer); cupid → director-only (403); director → only with
		// organizer evidence.
		if (room?.draw_mode !== 'director' || room?.status !== 'drawn') return;
		let evidence = organizer;
		if (evidence === null && myRooms.isOrganizer(code)) evidence = true;
		if (evidence === null && myRooms.has(code)) {
			// Joined by code on THIS device ⇒ not the creator (creators are
			// auto-joined at creation and never pass through join).
			evidence = false;
		}
		if (evidence === null) {
			// No evidence at all (e.g. organizer on a new device) — one probe.
			evidence = await probeOrganizer();
			if (evidence !== null) organizer = evidence;
		}
		if (evidence !== true) return;
		await fetchMatrix();
	}

	async function fetchMatrix(): Promise<void> {
		if (room?.draw_mode !== 'director') return; // defense-in-depth for the ACL rule
		matrixState = 'loading';
		try {
			directorMatrix = await api.rooms.directorMatrix(code);
			matrixState = 'ready';
		} catch (err) {
			directorMatrix = null;
			if (err instanceof ApiError && (err.status === 403 || err.status === 409)) {
				// not_organizer (evidence was wrong), honest_mode /
				// matrix_is_director_only (mode race) or room_not_drawn — hide.
				if (err.status === 403 && err.detail === 'not_organizer') organizer = false;
				matrixState = 'hidden';
			} else {
				matrixState = 'error';
			}
		}
	}

	// --- my assignment / reveal ---------------------------------------------------------

	async function loadAssignment(): Promise<void> {
		assignmentState = 'loading';
		try {
			assignment = await api.rooms.myAssignment(code);
			assignmentState = 'ready';
		} catch (err) {
			assignment = null;
			assignmentState = err instanceof ApiError && err.status === 409 ? 'not_ready' : 'error';
		}
	}

	function openGift(): void {
		if (boxOpen) return;
		hapticImpact('medium');
		if (reducedMotion) {
			revealed = true;
			boxOpen = true;
			hapticNotification('success');
			return;
		}
		boxOpen = true;
		// The lid transition (~700ms) + a beat for the box settle.
		revealTimer = setTimeout(() => {
			revealed = true;
			hapticNotification('success');
		}, 900);
	}

	// --- draw ------------------------------------------------------------------------------

	async function runDraw(): Promise<void> {
		if (drawing) return;
		drawing = true;
		drawError = null;
		try {
			await api.rooms.draw(code);
			hapticNotification('success');
			await loadRoom();
		} catch (err) {
			drawError = drawErrorMessage(err, nameOf);
			if (err instanceof ApiError && err.status === 409 && err.detail === 'room_not_in_lobby') {
				void loadRoom(); // someone drew first — sync to the drawn view
			}
			hapticNotification('error');
		} finally {
			drawing = false;
		}
	}

	// --- join -----------------------------------------------------------------------------

	async function joinRoom(): Promise<void> {
		if (joining) return;
		if (!auth.authenticated) {
			if (auth.phase === 'loading' || auth.phase === 'init') {
				joinError = 'Определяем способ входа — секунду…';
				return;
			}
			needsAuth = true;
			return;
		}
		joining = true;
		joinError = null;
		try {
			await api.rooms.join(code);
			// Carry-in (Stage 13 review): the /me device list promised the
			// room appears right after a successful join.
			myRooms.remember(code, room?.title ?? code);
			hapticNotification('success');
			await loadRoom();
		} catch (err) {
			if (err instanceof ApiError && err.status === 402 && err.requiredPlan !== null) {
				// Capacity paywall: the modal highlights required_plan. The
				// joiner is never the organizer (the creator is auto-joined),
				// so a pay attempt will honestly 403 inside the modal.
				upgrade = { open: true, highlight: err.requiredPlan, feature: 'лимит участников' };
				hapticSelect();
			} else if (err instanceof ApiError && err.status === 409 && err.detail === 'already_joined') {
				await loadRoom(); // token was ahead of the card — resync
			} else if (err instanceof ApiError && err.status === 409 && err.detail === 'room_not_in_lobby') {
				joinError = 'Жеребьёвка уже проведена — вход новых участников закрыт.';
				hapticNotification('error');
			} else {
				joinError = 'Не удалось войти в комнату — сервис недоступен, попробуйте ещё раз.';
				hapticNotification('error');
			}
		} finally {
			joining = false;
		}
	}

	async function guestThenJoin(): Promise<void> {
		const name = guestName.trim();
		if (!name || guestBusy) return;
		guestBusy = true;
		joinError = null;
		try {
			await auth.loginGuest(name);
			guestName = '';
			await joinRoom();
		} catch {
			// auth.error renders below the guest field.
		} finally {
			guestBusy = false;
		}
	}

	// --- share / copy ---------------------------------------------------------------------

	async function shareRoom(): Promise<void> {
		if (room === null) return;
		const url = `${window.location.origin}/r/${room.code}`;
		const text = `Тайный Санта: «${room.title}» — вход по коду ${room.code}`;
		hapticSelect();
		if (typeof navigator.share === 'function') {
			try {
				await navigator.share({ title: room.title, text, url });
				return;
			} catch {
				// Cancelled or unavailable — fall through to the chain.
			}
		}
		if (await openTelegramLink(`https://t.me/share/url?url=${encodeURIComponent(url)}&text=${encodeURIComponent(text)}`)) {
			return;
		}
		try {
			await navigator.clipboard.writeText(url);
			showToast('Ссылка скопирована — отправьте участникам');
		} catch {
			showToast(`Не удалось поделиться — скопируйте код: ${room.code}`);
		}
	}

	async function copyCode(): Promise<void> {
		if (room === null) return;
		try {
			await navigator.clipboard.writeText(room.code);
			showToast('Код скопирован');
			hapticSelect();
		} catch {
			showToast('Не удалось скопировать — перепишите код вручную');
		}
	}

	// --- local row updates (optimistic, from child components) ------------------------------

	function updateMyRow(patch: { wishlist_filled?: boolean; gift_status?: GiftStatus }): void {
		if (room === null || room.my_participant_id === undefined || room.participants === undefined) {
			return;
		}
		const myId = room.my_participant_id;
		room = {
			...room,
			participants: room.participants.map((p) =>
				p.participant_id === myId ? { ...p, ...patch } : p
			)
		};
	}

	async function onRoomPaid(): Promise<void> {
		const before = room?.plan_code;
		await loadRoom();
		showToast(
			room !== null && before !== undefined && room.plan_code !== before
				? 'Тариф активирован — комната обновлена'
				: 'Комната обновлена'
		);
	}
</script>

<svelte:head>
	<title>{room ? `${room.title} · Wenyro` : 'Комната · Wenyro'}</title>
</svelte:head>

<div class="stagger space-y-6">
	{#if loading && room === null}
		<section class="rounded-card border border-subtle bg-surface p-6">
			<p class="flex items-center gap-2 text-sm text-secondary">
				<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
				Загружаем комнату…
			</p>
		</section>
	{:else if roomError === 'not_found'}
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h1 class="text-2xl font-extrabold text-primary">Комната не найдена</h1>
			<p class="mt-2 text-sm text-secondary">
				Проверьте код: возможно, в нём опечатка, либо комната была удалена.
			</p>
			<a href="/" class="mt-4 inline-flex items-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent">
				На главную
			</a>
		</section>
	{:else if room === null}
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h1 class="text-xl font-extrabold text-primary">
				{roomError === 'auth' ? 'Сессия истекла' : 'Комната недоступна'}
			</h1>
			<p class="mt-2 text-sm text-secondary">
				{roomError === 'auth'
					? 'Обновите страницу — вход сработает заново автоматически.'
					: 'Сервис недоступен или произошла ошибка. Попробуйте ещё раз.'}
			</p>
			<button
				type="button"
				onclick={() => void loadRoom()}
				class="mt-4 inline-flex items-center gap-2 rounded-btn border border-subtle bg-elevated px-4 py-2 text-sm font-bold text-primary"
			>
				<RotateCw size={16} aria-hidden="true" />
				Повторить
			</button>
		</section>
	{:else if !isParticipant}
		<!-- Anonymous / non-participant: the compact public card. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<span class="inline-flex items-center gap-2 rounded-pill bg-elevated px-3 py-1 text-xs font-bold text-secondary ring-1 ring-subtle">
				{room.status === 'lobby' ? 'Идёт набор участников' : 'Жеребьёвка проведена'}
			</span>
			<h1 class="mt-4 text-2xl font-extrabold leading-tight text-primary">{room.title}</h1>
			{#if room.description}
				<p class="mt-2 text-sm leading-6 text-secondary">{room.description}</p>
			{/if}
			<div class="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-secondary">
				<span class="mono rounded-pill bg-elevated px-2.5 py-1 tracking-widest text-primary ring-1 ring-subtle">
					{room.code}
				</span>
				{#if room.budget_min !== null || room.budget_max !== null}
					<span>
						Бюджет:
						<span class="mono font-semibold text-primary">
							{room.budget_min !== null ? formatRub(room.budget_min) : '…'} – {room.budget_max !== null ? formatRub(room.budget_max) : '…'}
						</span>
					</span>
				{/if}
				<span>{pluralParticipants(room.participants_count)}</span>
				<span>тариф «{PLANS.find((plan) => plan.code === room.plan_code)?.label ?? room.plan_code}»</span>
			</div>

			<div class="mt-6 flex flex-col gap-3 sm:flex-row">
				{#if room.status === 'lobby'}
					<button
						type="button"
						onclick={() => void joinRoom()}
						disabled={joining}
						class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent disabled:opacity-50"
					>
						{#if joining}
							<LoaderCircle size={18} class="animate-spin" aria-hidden="true" />
							Входим…
						{:else}
							<LogIn size={18} aria-hidden="true" />
							Присоединиться к комнате
						{/if}
					</button>
				{:else}
					<p class="text-xs leading-5 text-secondary">
						Жеребьёвка уже проведена — новые участники не требуются.
					</p>
				{/if}
				<button
					type="button"
					onclick={() => void shareRoom()}
					class="inline-flex items-center justify-center gap-2 rounded-btn border border-subtle bg-elevated px-5 py-2.5 text-sm font-bold text-primary transition-colors duration-200 hover:border-accent"
				>
					<Share2 size={18} aria-hidden="true" />
					Поделиться
				</button>
			</div>

			{#if needsAuth && !auth.authenticated && room.status === 'lobby'}
				<div class="mt-4 rounded-input border border-gold/40 bg-gold/10 p-3">
					<p class="text-xs font-bold text-primary">Сначала представьтесь</p>
					<p class="mt-1 text-xs text-secondary">
						{auth.kind === 'telegram'
							? 'Завершаем вход через Telegram…'
							: 'Вы вне Telegram — войдите как веб-гость, это одно поле.'}
					</p>
					{#if auth.kind !== 'telegram'}
						<div class="mt-3 flex flex-col gap-2 sm:flex-row">
							<label for="room-guest-name" class="sr-only">Имя</label>
							<input
								id="room-guest-name"
								bind:value={guestName}
								required
								minlength="1"
								placeholder="Ваше имя"
								onkeydown={(event) => {
									if (event.key === 'Enter') {
										event.preventDefault();
										void guestThenJoin();
									}
								}}
								class="w-full rounded-input border border-subtle bg-surface px-3 py-2 text-sm text-primary placeholder:text-secondary"
							/>
							<button
								type="button"
								onclick={() => void guestThenJoin()}
								disabled={guestBusy}
								class="inline-flex shrink-0 items-center justify-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent disabled:opacity-50"
							>
								{#if guestBusy}
									<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
									Входим…
								{:else}
									<LogIn size={16} aria-hidden="true" />
									Войти и присоединиться
								{/if}
							</button>
						</div>
						{#if auth.error}
							<p class="mt-2 text-xs text-accent">Не удалось войти: {auth.error}. Попробуйте ещё раз.</p>
						{/if}
					{/if}
				</div>
			{/if}
			{#if joinError}
				<p role="alert" class="mt-4 rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
					{joinError}
				</p>
			{/if}
		</section>
	{:else}
		<!-- Participant view: lobby or reveal. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<div class="flex flex-wrap items-center gap-2">
				<span class="inline-flex items-center gap-1.5 rounded-pill bg-elevated px-3 py-1 text-xs font-bold text-secondary ring-1 ring-subtle">
					{room.status === 'lobby' ? 'Лобби — набор участников' : 'Жеребьёвка проведена'}
				</span>
				<span class="inline-flex items-center gap-1.5 rounded-pill bg-gold/15 px-3 py-1 text-xs font-bold text-primary ring-1 ring-gold/40">
					Режим: {MODE_LABELS[room.draw_mode ?? 'honest']}
				</span>
			</div>
			<h1 class="mt-4 text-2xl font-extrabold leading-tight text-primary">{room.title}</h1>
			{#if room.description}
				<p class="mt-2 text-sm leading-6 text-secondary">{room.description}</p>
			{/if}
			<div class="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-secondary">
				<button
					type="button"
					onclick={() => void copyCode()}
					title="Скопировать код комнаты"
					class="mono inline-flex items-center gap-1.5 rounded-pill bg-elevated px-2.5 py-1 tracking-widest text-primary ring-1 ring-subtle transition-colors duration-200 hover:text-accent"
				>
					{room.code}
					<Copy size={12} aria-hidden="true" />
				</button>
				{#if room.budget_min !== null || room.budget_max !== null}
					<span>
						Бюджет:
						<span class="mono font-semibold text-primary">
							{room.budget_min !== null ? formatRub(room.budget_min) : '…'} – {room.budget_max !== null ? formatRub(room.budget_max) : '…'}
						</span>
					</span>
				{/if}
				<span>{pluralParticipants(room.participants_count)}</span>
				<span>тариф «{PLANS.find((plan) => plan.code === room.plan_code)?.label ?? room.plan_code}»</span>
			</div>
			<div class="mt-4 flex flex-wrap gap-2">
				<button
					type="button"
					onclick={() => void shareRoom()}
					class="inline-flex items-center gap-2 rounded-btn border border-subtle bg-elevated px-4 py-2 text-sm font-bold text-primary transition-colors duration-200 hover:border-accent"
				>
					<Share2 size={16} aria-hidden="true" />
					Поделиться ссылкой
				</button>
				{#if room.status === 'lobby' && auth.kind === 'guest'}
					<!-- Stage 17: web guests lose their session with browser storage —
					     this one-shot link restores it on any device. Telegram users
					     have their account; anonymous visitors have no session to save. -->
					<button
						type="button"
						onclick={() => void copyRecoveryLink()}
						disabled={recoveryBusy}
						class="inline-flex items-center gap-2 rounded-btn border border-gold bg-gold/15 px-4 py-2 text-sm font-bold text-primary transition-colors duration-200 hover:border-gold disabled:opacity-60"
					>
						<Copy size={16} aria-hidden="true" />
						{recoveryBusy ? 'Готовим ссылку…' : 'Скопировать личную ссылку-ключ'}
					</button>
				{/if}
				{#if organizer === true || (organizer === null && myRooms.isOrganizer(code))}
					<button
						type="button"
						onclick={() => (upgrade = { open: true, highlight: null, feature: null })}
						class="inline-flex items-center gap-2 rounded-btn border border-gold bg-gold/15 px-4 py-2 text-sm font-bold text-primary transition-colors duration-200 hover:border-gold"
					>
						Улучшить тариф
					</button>
				{/if}
			</div>
			{#if recoveryNote !== null}
				<p class="mt-3 text-xs leading-5 text-secondary" role="status">
					{recoveryNote}
					{#if recoveryUrl !== null && recoveryNote?.includes('вручную')}
						<code class="mono mt-1 block break-all text-[11px] text-primary select-all">{recoveryUrl}</code>
					{/if}
				</p>
			{/if}
		</section>

		<!-- Reveal (drawn): the CSS-3D box ceremony → GiftCard. -->
		{#if room.status === 'drawn'}
			<section class="rounded-card border border-subtle bg-surface p-6">
				{#if assignmentState === 'loading'}
					<p class="flex items-center gap-2 text-sm text-secondary">
						<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
						Загружаем вашего подопечного…
					</p>
				{:else if assignmentState === 'not_ready'}
					<p class="text-sm text-secondary">
						Жребий брошен, но ваша пара ещё не готова — обновите комнату через минуту.
					</p>
					<button
						type="button"
						onclick={() => void loadAssignment()}
						class="mt-3 inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-elevated px-3 py-1.5 text-xs font-bold text-primary"
					>
						<RotateCw size={14} aria-hidden="true" />
						Обновить
					</button>
				{:else if assignmentState === 'error'}
					<p class="text-sm text-secondary">Не удалось загрузить вашего подопечного — сервис недоступен.</p>
					<button
						type="button"
						onclick={() => void loadAssignment()}
						class="mt-3 inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-elevated px-3 py-1.5 text-xs font-bold text-primary"
					>
						<RotateCw size={14} aria-hidden="true" />
						Повторить
					</button>
				{:else if assignment !== null}
					{#if revealed}
						<GiftCard
							roomCode={code}
							assignment={assignment}
							initialStatus={myCard?.gift_status ?? 'pending'}
							onStatusChange={(status) => updateMyRow({ gift_status: status })}
							onOpenAi={() => (aiOpen = true)}
						/>
					{:else}
						<div class="reveal-stage">
							<button
								type="button"
								class="giftbox-float"
								class:open={boxOpen}
								onclick={openGift}
								aria-label="Открыть коробку и узнать подопечного"
							>
								<span class="giftbox" class:open={boxOpen}>
									<span class="giftbox-body"></span>
									<span class="giftbox-ribbon-v"></span>
									<span class="giftbox-lid"></span>
									<span class="giftbox-glint"></span>
								</span>
							</button>
							<span class="giftbox-shadow" class:open={boxOpen}></span>
							<p class="mt-5 text-center text-sm font-bold text-primary">
								{boxOpen ? 'Секрет вот-вот раскроется…' : 'Ваш подарок назначен — откройте коробку!'}
							</p>
						</div>
					{/if}
				{/if}
			</section>
		{/if}

		<!-- Anonymous chats (drawn only): the drawer renders its own card. -->
		{#if room.status === 'drawn'}
			<ChatDrawer roomCode={code} />
		{/if}

		<!-- Organizer panel: only with organizer evidence, lobby only. -->
		{#if room.status === 'lobby' && organizer === true}
			<section class="rounded-card border border-subtle bg-surface p-6">
				<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">
					Панель организатора
				</h2>
				<p class="mt-2 text-xs leading-5 text-secondary">
					Режим «{MODE_LABELS[room.draw_mode ?? 'honest']}» задаётся при создании комнаты и
					после не меняется. Минимум для жеребьёвки — 3 участника.
				</p>

				{#if room.draw_mode === 'cupid' || room.draw_mode === 'director'}
					<div class="mt-4">
						<CupidMatrix
							roomCode={code}
							participants={room.participants ?? []}
							planCode={room.plan_code}
							{validation}
							onChanged={() => void runValidation()}
							onUpgradeRequired={(plan, feature) =>
								(upgrade = { open: true, highlight: plan, feature })}
						/>
					</div>
				{:else}
					<p class="mt-3 text-xs text-secondary">
						В честном режиме правила не нужны — жеребьёвка случайна и никто, включая
						организатора, не видит матрицу пар.
					</p>
				{/if}

				<div class="mt-5 flex flex-col gap-3">
					{#if drawError}
						<p role="alert" class="rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
							{drawError}
						</p>
					{/if}
					<button
						type="button"
						onclick={() => void runDraw()}
						disabled={drawing || validation.kind !== 'valid'}
						title={validation.kind === 'invalid' ? (validation.message ?? '') : undefined}
						class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent disabled:opacity-50"
					>
						{#if drawing}
							<LoaderCircle size={18} class="animate-spin" aria-hidden="true" />
							Бросаем жребий…
						{:else}
							Запустить жеребьёвку
						{/if}
					</button>
					<p class="text-xs text-secondary">
						{#if validation.kind === 'valid'}
							Все участники получат подопечного сразу после жребия.
						{:else if validation.kind === 'invalid' && validation.message}
							{validation.message}
						{:else if validation.kind === 'checking'}
							Проверяем правила…
						{:else}
							Кнопка активна, когда жеребьёвка сходится.
						{/if}
					</p>
				</div>
			</section>
		{/if}

		<!-- Director matrix (director mode only; honest never requests it). -->
		{#if showMatrix}
			<section class="rounded-card border border-subtle bg-surface p-6">
				<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">
					Прогресс подарков
				</h2>
				{#if matrixState === 'loading'}
					<p class="mt-4 flex items-center gap-2 text-sm text-secondary">
						<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
						Загружаем матрицу…
					</p>
				{:else if matrixState === 'error'}
					<p class="mt-4 text-sm text-secondary">Матрица недоступна — сервис не ответил.</p>
					<button
						type="button"
						onclick={() => void fetchMatrix()}
						class="mt-3 inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-elevated px-3 py-1.5 text-xs font-bold text-primary"
					>
						<RotateCw size={14} aria-hidden="true" />
						Повторить
					</button>
				{:else if directorMatrix !== null}
					<p class="mt-2 text-xs text-secondary">
						Режим «Офис»: вы видите, кто кому дарит и на каком этапе подарок.
					</p>
					<div class="mt-4 flex flex-col gap-2">
						{#each ['bought', 'gifted'] as stage (stage)}
							{@const count = stage === 'bought' ? directorMatrix.progress.bought : directorMatrix.progress.gifted}
							{@const pct = directorMatrix.progress.total > 0 ? Math.round((count / directorMatrix.progress.total) * 100) : 0}
							<div class="flex items-center gap-3">
								<span class="w-24 shrink-0 text-xs font-bold text-secondary">
									{stage === 'bought' ? 'Куплено' : 'Вручено'}
								</span>
								<span class="h-2 flex-1 overflow-hidden rounded-pill bg-elevated">
									<span
										class="block h-full rounded-pill {stage === 'bought' ? 'bg-gold' : 'bg-success'}"
										style="width: {pct}%"
									></span>
								</span>
								<span class="mono shrink-0 text-xs font-semibold text-primary">{count}/{directorMatrix.progress.total}</span>
							</div>
						{/each}
					</div>
					<ul class="mt-5 flex flex-col gap-2">
						{#each directorMatrix.pairs as pair (pair.giver.participant_id)}
							<li class="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-input border border-subtle bg-elevated px-3 py-2 text-xs">
								<span class="font-bold text-primary">{pair.giver.display_name}</span>
								<ArrowRight size={12} class="shrink-0 text-secondary" aria-hidden="true" />
								<span class="font-bold text-primary">{pair.receiver.display_name}</span>
								<span
									class="ml-auto rounded-pill px-2 py-0.5 text-[10px] font-bold {pair.gift_status === 'gifted'
										? 'bg-success/15 text-success ring-1 ring-success/40'
										: pair.gift_status === 'bought'
											? 'bg-gold/15 text-gold ring-1 ring-gold/40'
											: 'bg-surface text-secondary ring-1 ring-subtle'}"
								>
									{STATUS_LABELS[pair.gift_status]}
								</span>
							</li>
						{/each}
					</ul>
				{/if}
			</section>
		{/if}

		<!-- Participants. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">
				Участники
			</h2>
			{#if room.participants === undefined || room.participants.length === 0}
				<p class="mt-4 text-sm text-secondary">Список загружается…</p>
			{:else}
				<p class="mt-2 text-xs text-secondary">
					Вишлисты скрыты до жеребьёвки: их увидит только назначенный Тайный Санта.
				</p>
				<ul class="mt-4 flex flex-col gap-2">
					{#each room.participants as participant (participant.participant_id)}
						{@const isMe = participant.participant_id === room.my_participant_id}
						<li class="flex items-center gap-3 rounded-input border border-subtle bg-elevated p-3 {isMe ? 'ring-1 ring-accent/50' : ''}">
							{#if participant.avatar_url}
								<img src={participant.avatar_url} alt="" class="h-10 w-10 shrink-0 rounded-pill object-cover" />
							{:else}
								<span class="flex h-10 w-10 shrink-0 items-center justify-center rounded-pill bg-surface text-sm font-extrabold text-primary ring-1 ring-subtle">
									{participant.display_name.slice(0, 1).toUpperCase()}
								</span>
							{/if}
							<div class="min-w-0 flex-1">
								<p class="truncate text-sm font-bold text-primary">
									{participant.display_name}
									{#if isMe}<span class="ml-1 font-medium text-secondary">· вы</span>{/if}
								</p>
								<div class="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-secondary">
									{#if participant.wishlist_filled}
										<span class="inline-flex items-center gap-1 text-success">
											<BadgeCheck size={12} aria-hidden="true" />
											вишлист заполнен
										</span>
									{:else}
										<span>вишлист пуст</span>
									{/if}
									{#if room.status === 'drawn'}
										<span>{STATUS_LABELS[participant.gift_status]}</span>
									{/if}
								</div>
							</div>
							{#if !isMe}
								<!-- No endpoint exposes another participant's wishlist
								     (rooms.py ships five card keys only) — disabled with
								     a hint instead of inventing one. -->
								<button
									type="button"
									disabled
									title="Вишлист участника скрыт — его увидит только назначенный Санта"
									class="inline-flex h-8 w-8 shrink-0 cursor-not-allowed items-center justify-center rounded-pill text-secondary opacity-60"
								>
									<EyeOff size={14} aria-hidden="true" />
								</button>
							{/if}
						</li>
					{/each}
				</ul>
			{/if}
		</section>

		<!-- My room-scoped wishlist. -->
		<section class="rounded-card border border-subtle bg-surface p-6">
			<div class="flex flex-wrap items-center justify-between gap-3">
				<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">
					Мои пожелания для этой комнаты
				</h2>
				<button
					type="button"
					onclick={() => {
						showRoomWishlistForm = !showRoomWishlistForm;
					}}
					class="inline-flex items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-xs font-bold text-on-accent"
				>
					{showRoomWishlistForm ? 'Скрыть форму' : 'Добавить пожелание'}
				</button>
			</div>
			<p class="mt-2 text-xs leading-5 text-secondary">
				Эти пожелания увидит только ваш Тайный Санта — по ним он и выберет подарок.
			</p>
			<WishlistEditor
				roomCode={code}
				filled={myCard?.wishlist_filled ?? false}
				bind:showAddForm={showRoomWishlistForm}
				onItemsChange={(filled) => updateMyRow({ wishlist_filled: filled })}
			/>
		</section>
	{/if}
</div>

{#if upgrade.open && room !== null}
	<UpgradeModal
		roomCode={code}
		currentPlan={room.plan_code}
		highlightPlan={upgrade.highlight}
		feature={upgrade.feature}
		onClose={() => (upgrade = { open: false, highlight: null, feature: null })}
		onRoomPaid={() => void onRoomPaid()}
	/>
{/if}

{#if aiOpen}
	<AiConciergeModal
		roomCode={code}
		initialProfile={aiPrefill}
		onClose={() => (aiOpen = false)}
	/>
{/if}

{#if toast}
	<div
		role="status"
		class="fixed bottom-4 left-1/2 z-[60] -translate-x-1/2 rounded-pill border border-subtle bg-surface px-4 py-2 text-center text-xs font-bold text-primary"
	>
		{toast}
	</div>
{/if}

<style>
	/*
	 * The 3D reveal — pure CSS (no 3D libs), theme tokens only: every color
	 * below is a var() reference from app.css (incl. --snow-rgb for the
	 * glint and color-mix() for depth shadows, so light themes stay light).
	 */

	.reveal-stage {
		display: flex;
		flex-direction: column;
		align-items: center;
		padding: 32px 0 8px;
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
		width: 200px;
		height: 170px;
		transform-style: preserve-3d;
		transition: transform 0.8s cubic-bezier(0.24, 0.9, 0.34, 1);
	}

	.giftbox.open {
		transform: rotateX(12deg) rotateY(-10deg) translateZ(8px);
	}

	.giftbox-body {
		position: absolute;
		inset: 36px 12px 0;
		background: var(--bg-elevated);
		border: 1px solid var(--border-subtle);
		border-radius: 4px 4px 16px 16px;
		box-shadow:
			inset 0 -18px 28px color-mix(in srgb, var(--bg-base) 45%, transparent),
			inset 0 6px 12px color-mix(in srgb, var(--snow-rgb) 6%, transparent);
	}

	.giftbox-ribbon-v {
		position: absolute;
		top: 36px;
		bottom: 0;
		left: 50%;
		width: 20px;
		margin-left: -10px;
		background: var(--accent-gold);
		border-radius: 0 0 6px 6px;
		opacity: 0.92;
	}

	.giftbox-lid {
		position: absolute;
		inset: 4px 6px auto;
		height: 36px;
		background: var(--bg-elevated);
		border: 1px solid var(--border-subtle);
		border-radius: 10px;
		transform-origin: 50% 100%;
		transition:
			transform 0.7s cubic-bezier(0.3, 0.9, 0.35, 1),
			translate 0.7s cubic-bezier(0.3, 0.9, 0.35, 1);
		z-index: 2;
	}

	.giftbox-lid::after {
		/* The lid's own ribbon segment. */
		content: '';
		position: absolute;
		top: 0;
		bottom: 0;
		left: 50%;
		width: 20px;
		transform: translateX(-50%);
		background: var(--accent-gold);
		opacity: 0.92;
		border-radius: 9px 9px 0 0;
	}

	.giftbox-lid::before {
		/* The bow: one rounded leaf over the lid's center. */
		content: '';
		position: absolute;
		top: -14px;
		left: 50%;
		width: 34px;
		height: 16px;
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
		border-radius: 16px;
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
		width: 170px;
		height: 16px;
		margin-top: 14px;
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
		.giftbox-float,
		.giftbox-glint::before {
			animation: none;
		}
	}
</style>
