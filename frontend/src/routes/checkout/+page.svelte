<script lang="ts">
	/**
	 * /checkout?plan=<plan_code>[&room=<room_code>] — the PUBLIC purchase
	 * page (Stage 17, Cashera compliance). Works without a session and
	 * without a room:
	 *
	 * 1. anonymous → POST /auth/web-guest «Организатор» (+ email for the
	 *    receipt) → the HttpOnly cookie session is set;
	 * 2. «new room» mode → POST /rooms (fixed honest defaults, plan free —
	 *    the plan applies at create-order, never at creation);
	 * 3. an already-organized room may be picked instead (GET /rooms/mine;
	 *    `&room=` preselects it when present there) → step 2 is skipped;
	 * 4. POST /billing/create-order {room_code, plan_code, promo_code?}.
	 *
	 * Responses: payment_url → redirect; provider_state ("not_configured" /
	 * "unavailable") → a calm status screen (the pending order EXISTS, the
	 * form appears after activation); 409 pending_order_exists →
	 * «Отменить и продолжить» (cancel-order endpoint) → retry.
	 *
	 * The promo field previews via /billing/promo-preview (soft-200; an
	 * invalid code is an inline hint, never a blocker — just erase it).
	 * The pay button stays DISABLED until the offer/refund checkbox is on.
	 */

	import { page } from '$app/state';
	import { api, ApiError, type PlanCode, type PromoPreviewResponse } from '$lib/api';
	import { formatRub } from '$lib/format';
	import { myRooms } from '$lib/myRooms.svelte';
	import { PLANS } from '$lib/plans';
	import { auth } from '$lib/stores/auth.svelte';
	import { hapticNotification, hapticSelect } from '$lib/telegram';
	import { untrack } from 'svelte';
	import { Check, LoaderCircle, RotateCw } from 'lucide-svelte';

	const PAYMENT_METHODS = 'СБП / QR / SberPay / T-Pay / карты МИР';

	// --- inputs -----------------------------------------------------------------
	const planCode = $derived(
		PLANS.find((p) => p.code === (page.url.searchParams.get('plan') ?? ''))?.code ?? null
	);
	const plan = $derived(PLANS.find((p) => p.code === planCode) ?? null);
	const urlRoom = $derived(page.url.searchParams.get('room') ?? '');

	let title = $state('');
	let email = $state('');
	let promo = $state('');
	let agreed = $state(false);

	// --- rooms/mine ----------------------------------------------------------------
	let mineState = $state<'loading' | 'ready' | 'anon' | 'error'>('loading');
	let mine = $state<Array<{ code: string; title: string; plan_code: string }>>([]);
	let useRoom = $state<string | null>(null);

	async function loadMine(): Promise<void> {
		if (!auth.authenticated) {
			mineState = 'anon';
			return;
		}
		try {
			const data = await api.rooms.mine();
			mine = data.rooms;
			mineState = 'ready';
			// Preselect the URL room only when it is genuinely ours.
			if (urlRoom && mine.some((room) => room.code === urlRoom)) useRoom = urlRoom;
		} catch {
			mineState = 'error';
		}
	}

	// Re-evaluate rooms when the auth identity settles or flips.
	$effect(() => {
		if (auth.phase !== 'ready') return;
		if (auth.user !== null) void auth.user.id;
		untrack(() => void loadMine());
	});

	// --- amount preview -----------------------------------------------------------
	let preview = $state<PromoPreviewResponse | null>(null);
	let previewSeq = 0;

	const currentPlanPrice = $derived(plan?.priceRub ?? 0);
	/** What the buyer actually pays: preview amount (promo/room-aware). */
	const amountRub = $derived(
		preview?.valid === true ? (preview.amount_rub ?? currentPlanPrice) : currentPlanPrice
	);
	const promoInvalid = $derived(preview?.valid === false);

	async function refreshPreview(): Promise<void> {
		if (planCode === null) return;
		const code = promo.trim();
		const roomCode = useRoom ?? undefined;
		const seq = ++previewSeq;
		try {
			const result = await api.billing.promoPreview({
				plan_code: planCode,
				promo_code: code === '' ? undefined : code,
				room_code: roomCode
			});
			if (seq === previewSeq) preview = result;
		} catch {
			if (seq === previewSeq) preview = null;
		}
	}

	// Debounced: promo typing and room switching re-price the order.
	let previewTimer: ReturnType<typeof setTimeout> | null = null;
	function schedulePreview(): void {
		if (previewTimer !== null) clearTimeout(previewTimer);
		previewTimer = setTimeout(() => void refreshPreview(), 350);
	}
	$effect(() => {
		void promo;
		void useRoom;
		schedulePreview();
		return () => {
			if (previewTimer !== null) clearTimeout(previewTimer);
		};
	});
	$effect(() => {
		if (planCode !== null) untrack(() => void refreshPreview());
	});

	// --- purchase flow -----------------------------------------------------------------
	let buying = $state(false);
	let flowError = $state<string | null>(null);
	let pendingConflict = $state<string | null>(null);
	type StatusScreen = {
		orderId: string;
		kind: 'pending' | 'paid';
		providerState?: 'not_configured' | 'unavailable';
		amountRub: number;
		planLabel: string;
		roomCode: string;
		email: string;
	};
	let statusScreen = $state<StatusScreen | null>(null);

	function orderErrorMessage(err: unknown): string {
		if (err instanceof ApiError) {
			switch (err.detail) {
				case 'pending_order_exists':
					return 'У комнаты уже есть неоплаченный заказ.';
				case 'already_have_plan':
					return 'Этот тариф уже активен для выбранной комнаты.';
				case 'promo_invalid':
					return 'Промокод не принят — проверьте написание или срок действия.';
				case 'free_plan':
					return 'Бесплатный тариф не нужно оплачивать.';
				case 'downgrade_not_supported':
					return 'Выбранная комната уже на тарифе выше — выберите другую комнату.';
				case 'room_not_found':
					return 'Комната не найдена — выберите другую.';
			}
		}
		return 'Сервис недоступен — проверьте соединение и попробуйте ещё раз.';
	}

	async function createRoom(): Promise<string> {
		const room = await api.rooms.create({
			title: title.trim(),
			description: '',
			budget_min: 500,
			budget_max: 3000,
			draw_mode: 'honest',
			no_mutual_pairs: false,
			theme_preset: 'midnight_velvet',
			plan_code: 'free'
		});
		myRooms.remember(room.code, room.title, true);
		return room.code;
	}

	async function buy(): Promise<void> {
		if (buying || planCode === null || !agreed) return;
		buying = true;
		flowError = null;
		pendingConflict = null;
		try {
			// Step 1: a session (web-guest «Организатор») for anonymous buyers.
			if (!auth.authenticated) {
				const mail = email.trim();
				await auth.loginGuest('Организатор', mail === '' ? undefined : mail);
			}
			// Step 2: the room (new with this plan, or the picked existing one).
			let roomCode: string;
			if (useRoom !== null) {
				roomCode = useRoom;
			} else {
				if (title.trim().length === 0) {
					flowError = 'Введите название комнаты — например, «Новый год в отделе».';
					return;
				}
				roomCode = await createRoom();
			}
			// Step 3: the order.
			const promoCode = promo.trim() === '' ? undefined : promo.trim();
			const order = await api.billing.createOrder({
				room_code: roomCode,
				plan_code: planCode,
				promo_code: promoCode
			});
			if (order.provider_state !== undefined && order.payment_url === null) {
				statusScreen = {
					orderId: order.order_id,
					kind: 'pending',
					providerState: order.provider_state,
					amountRub: order.amount_rub ?? amountRub,
					planLabel: PLANS.find((p) => p.code === (order.plan_code ?? planCode))?.label ?? '',
					roomCode: order.room_code ?? roomCode,
					email: order.email ?? (auth.user?.email ?? '')
				};
				return;
			}
			if (order.status === 'paid' && order.payment_url === null) {
				// 100% promo: paid instantly — no payment form to open.
				hapticNotification('success');
				statusScreen = {
					orderId: order.order_id,
					kind: 'paid',
					amountRub: 0,
					planLabel: PLANS.find((p) => p.code === planCode)?.label ?? '',
					roomCode,
					email: auth.user?.email ?? ''
				};
				return;
			}
			if (order.payment_url !== null) {
				window.location.href = order.payment_url;
				return;
			}
			flowError = 'Заказ создан без ссылки на оплату — попробуйте ещё раз.';
		} catch (err) {
			if (err instanceof ApiError && err.detail === 'pending_order_exists') {
				pendingConflict =
					(err.body.detail as { order_id?: string }).order_id ?? null;
				flowError = orderErrorMessage(err);
				hapticNotification('error');
			} else {
				flowError = orderErrorMessage(err);
				hapticNotification('error');
			}
		} finally {
			buying = false;
		}
	}

	async function cancelAndRetry(): Promise<void> {
		if (pendingConflict === null || planCode === null) return;
		buying = true;
		flowError = null;
		try {
			await api.billing.cancelOrder(pendingConflict);
			pendingConflict = null;
		} catch (err) {
			flowError = orderErrorMessage(err);
		} finally {
			buying = false;
		}
		// The old order is gone — retry the purchase immediately.
		if (flowError === null) await buy();
	}
</script>

<svelte:head>
	<title>Оформление тарифа · Wenyro</title>
</svelte:head>

{#if statusScreen !== null}
	<!-- Calm order-status screen: pending = the payment form comes after the
	     provider key activation (Stage 17 contract); paid = 100% promo. -->
	<section class="stagger rounded-card border border-subtle bg-surface p-6">
		<span class="inline-flex items-center gap-2 rounded-pill bg-success/15 px-3 py-1 text-xs font-bold text-success ring-1 ring-success/40">
			<Check size={12} aria-hidden="true" />
			{statusScreen.kind === 'paid' ? 'Оплата прошла' : 'Заказ сохранён'}
		</span>
		{#if statusScreen.kind === 'paid'}
			<h1 class="mt-4 text-xl font-extrabold leading-tight text-primary">
				Тариф «{statusScreen.planLabel}» уже активирован — промокод закрыл сумму полностью.
			</h1>
			<p class="mt-2 text-sm leading-6 text-secondary">
				Код комнаты: <span class="mono font-bold tracking-widest text-primary">{statusScreen.roomCode}</span>.
			</p>
		{:else}
			<h1 class="mt-4 text-xl font-extrabold leading-tight text-primary">
				Заказ #{statusScreen.orderId.slice(0, 8)} создан — подключение платёжной формы СБП/МИР на финальной проверке
			</h1>
			<p class="mt-2 text-sm leading-6 text-secondary">
				Оплата откроется сразу после активации ключа — обычно в течение дня.
				Сохраните эту информацию: тариф привязан к коду комнаты.
			</p>
			<dl class="mt-5 flex flex-col gap-2 rounded-input border border-subtle bg-elevated p-4 text-sm">
				<div class="flex justify-between gap-3">
					<dt class="text-secondary">Тариф</dt>
					<dd class="font-bold text-primary">{statusScreen.planLabel}</dd>
				</div>
				<div class="flex justify-between gap-3">
					<dt class="text-secondary">Сумма</dt>
					<dd class="mono font-bold text-primary">{formatRub(statusScreen.amountRub)}</dd>
				</div>
				<div class="flex justify-between gap-3">
					<dt class="text-secondary">Код комнаты</dt>
					<dd class="mono font-bold tracking-widest text-primary">{statusScreen.roomCode}</dd>
				</div>
				{#if statusScreen.email !== ''}
					<div class="flex justify-between gap-3">
						<dt class="text-secondary">Email для чека</dt>
						<dd class="truncate font-bold text-primary">{statusScreen.email}</dd>
					</div>
				{/if}
			</dl>
		{/if}
		<a
			href="/"
			class="mt-5 inline-flex items-center justify-center rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent"
		>
			На главную
		</a>
	</section>
{:else if planCode === null}
	<section class="stagger rounded-card border border-subtle bg-surface p-6">
		<h1 class="text-xl font-extrabold text-primary">Тариф не найден</h1>
		<p class="mt-2 text-sm text-secondary">
			Похоже, ссылка неполная — выберите тариф на странице тарифов.
		</p>
		<a
			href="/pricing"
			class="mt-4 inline-flex items-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent"
		>
			К тарифам
		</a>
	</section>
{:else}
	<div class="stagger space-y-6">
		<section class="rounded-card border border-subtle bg-surface p-6">
			<h1 class="text-2xl font-extrabold text-primary">{plan?.label}</h1>
			<p class="mt-2 text-sm leading-6 text-secondary">{plan?.feature}</p>
			<p class="mono mt-4 text-lg font-extrabold text-primary">
				{formatRub(amountRub)}
			</p>
			<p class="mt-1 text-xs text-secondary">Способы оплаты: {PAYMENT_METHODS}</p>
			{#if amountRub !== currentPlanPrice}
				<p class="mt-1 text-[11px] text-secondary">
					Полный тариф — {formatRub(currentPlanPrice)}; к оплате — с учётом выбранной комнаты и промокода.
				</p>
			{/if}
		</section>

		<section class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">Комната</h2>
			{#if mineState === 'ready' && mine.length > 0}
				<p class="mt-2 text-xs leading-5 text-secondary">
					Тариф применяется к одной комнате. Выберите существующую — или создадим новую сразу с этим тарифом.
				</p>
				<div class="mt-4 flex flex-col gap-2">
					<label class="flex cursor-pointer items-center gap-3 rounded-input border border-subtle bg-elevated p-3 {useRoom === null ? 'ring-1 ring-accent/50' : ''}">
						<input type="radio" name="room-choice" class="accent-[var(--accent)]" checked={useRoom === null} onchange={() => (useRoom = null)} />
						<span class="text-sm font-bold text-primary">Создать новую комнату</span>
					</label>
					{#each mine as room (room.code)}
						<label class="flex cursor-pointer items-center gap-3 rounded-input border border-subtle bg-elevated p-3 {useRoom === room.code ? 'ring-1 ring-accent/50' : ''}">
							<input type="radio" name="room-choice" class="accent-[var(--accent)]" checked={useRoom === room.code} onchange={() => { useRoom = room.code; hapticSelect(); }} />
							<span class="min-w-0 flex-1 truncate text-sm font-bold text-primary">{room.title}</span>
							<span class="mono shrink-0 text-[10px] tracking-widest text-secondary">{room.code}</span>
						</label>
					{/each}
				</div>
			{:else}
				<p class="mt-2 text-xs leading-5 text-secondary">
					Создадим новую комнату сразу с этим тарифом.
				</p>
			{/if}

			{#if useRoom === null}
				<div class="mt-4 flex flex-col gap-3">
					<div class="flex flex-col gap-2">
						<label for="checkout-title" class="text-xs font-bold text-secondary">Название комнаты</label>
						<input
							id="checkout-title"
							bind:value={title}
							required
							maxlength="200"
							placeholder="Новый год в отделе"
							class="w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
						/>
					</div>
					<div class="flex flex-col gap-2">
						<label for="checkout-email" class="text-xs font-bold text-secondary">
							Email для чека и доступа <span class="font-medium opacity-80">(необязательно)</span>
						</label>
						<input
							id="checkout-email"
							bind:value={email}
							type="email"
							autocomplete="email"
							placeholder="you@example.com"
							class="w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
						/>
					</div>
				</div>
			{/if}
		</section>

		<section class="rounded-card border border-subtle bg-surface p-6">
			<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">Промокод</h2>
			<input
				bind:value={promo}
				autocomplete="off"
				spellcheck="false"
				placeholder="НОВЫЙГОД"
				class="mono mt-3 w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
			/>
			{#if promoInvalid}
				<p class="mt-2 text-xs text-gold">
					Промокод не найден или истёк — оплату он не блокирует, можно просто стереть.
				</p>
			{:else if preview?.valid === true}
				<p class="mt-2 text-xs text-success">Промокод принят — пересчитали сумму выше.</p>
			{/if}
		</section>

		<section class="rounded-card border border-subtle bg-surface p-6">
			<label class="flex cursor-pointer items-start gap-3">
				<input type="checkbox" bind:checked={agreed} class="mt-0.5 accent-[var(--accent)]" />
				<span class="text-xs leading-5 text-secondary">
					Я согласен с
					<a href="/legal/terms" class="text-primary underline underline-offset-4">Условиями оферты</a>
					и
					<a href="/legal/refund" class="text-primary underline underline-offset-4">Правилами возврата</a>.
				</span>
			</label>

			{#if flowError}
				<p role="alert" class="mt-4 rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
					{flowError}
				</p>
			{/if}
			{#if pendingConflict !== null}
				<button
					type="button"
					onclick={() => void cancelAndRetry()}
					disabled={buying}
					class="mt-3 inline-flex w-full items-center justify-center gap-2 rounded-btn border border-subtle bg-elevated px-4 py-2 text-sm font-bold text-primary disabled:opacity-50"
				>
					<RotateCw size={16} aria-hidden="true" />
					Отменить и продолжить
				</button>
			{/if}

			<button
				type="button"
				onclick={() => void buy()}
				disabled={!agreed || buying}
				class="mt-4 inline-flex w-full items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent disabled:cursor-not-allowed disabled:opacity-50"
			>
				{#if buying}
					<LoaderCircle size={18} class="animate-spin" aria-hidden="true" />
					Оформляем…
				{:else}
					Перейти к оплате — {formatRub(amountRub)}
				{/if}
			</button>
			{#if !agreed}
				<p class="mt-2 text-center text-[11px] text-secondary">
					Сначала подтвердите согласие с условиями — кнопка оплаты активируется.
				</p>
			{/if}
		</section>
	</div>
{/if}
