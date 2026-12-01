<script lang="ts">
	/**
	 * UpgradeModal — room tariff comparison + checkout (owner directives).
	 *
	 * Backend contract (billing.py create-order, verified Stage 14):
	 * - organizer-only: non-organizers (e.g. a joiner hitting the 402
	 *   capacity paywall) get 403 not_organizer — the honest message tells
	 *   them only the organizer can pay.
	 * - UPGRADE-ONLY charge math: the charge is
	 *   target_price - current_price (promo percent on that difference),
	 *   so the modal shows «к оплате» = the difference, not the sticker
	 *   price, when the room is already on a paid plan.
	 * - 100% promo → status "paid", payment_url null (the room plan is
	 *   applied immediately → the page refetches); otherwise status
	 *   "pending" + payment_url (opened via Telegram openLink / window.open)
	 *   and «Я оплатил» re-reads the room.
	 * - Errors: 409 pending_order_exists / already_have_plan, 422
	 *   promo_invalid / free_plan / downgrade_not_supported /
	 *   unknown_plan_code, 503 provider_not_configured.
	 *
	 * Prices come from lib/plans.ts — the documented mirror of the
	 * backend's PLAN_LIMITS (backend has no plan-listing endpoint).
	 * Currency toggle RUB ₽ / BYN Br / KZT ₸ is DISPLAY ONLY
	 * («Ориентировочный пересчёт. Списание в ₽»).
	 */

	import { api, ApiError, type PlanCode } from '$lib/api';
	import { focusFirstIn, handleTabTrap } from '$lib/focus';
	import { formatPlanPrice, PLANS, type DisplayCurrency } from '$lib/plans';
	import { openExternalLink, hapticNotification, hapticSelect } from '$lib/telegram';
	import { BadgeCheck, Check, CreditCard, LoaderCircle, Sparkles, Tag, X } from 'lucide-svelte';

	type Props = {
		roomCode: string;
		currentPlan: PlanCode;
		/** 402 required_plan — highlighted with «нужно для комнаты». */
		highlightPlan?: PlanCode | null;
		/** Which gate opened the modal (e.g. «лимит участников», «сводные пары»). */
		feature?: string | null;
		onClose: () => void;
		/** The room's plan may have changed (paid grant or «Я оплатил») — refetch. */
		onRoomPaid: () => void;
	};

	let { roomCode, currentPlan, highlightPlan = null, feature = null, onClose, onRoomPaid }: Props =
		$props();

	const CURRENCIES: Array<{ value: DisplayCurrency; label: string }> = [
		{ value: 'RUB', label: '₽ RUB' },
		{ value: 'BYN', label: 'Br BYN' },
		{ value: 'KZT', label: '₸ KZT' }
	];

	let currency = $state<DisplayCurrency>('RUB');
	let promo = $state('');
	let purchasing = $state<PlanCode | null>(null);
	let orderNote = $state<string | null>(null);
	let orderError = $state<string | null>(null);
	let dialogEl = $state<HTMLElement | null>(null);

	const currentPrice = $derived(PLANS.find((plan) => plan.code === currentPlan)?.priceRub ?? 0);

	$effect(() => {
		focusFirstIn(dialogEl);
		function onKey(event: KeyboardEvent): void {
			if (event.key === 'Escape') {
				onClose();
				return;
			}
			if (dialogEl !== null && handleTabTrap(dialogEl, event)) event.preventDefault();
		}
		window.addEventListener('keydown', onKey);
		return () => window.removeEventListener('keydown', onKey);
	});

	function pickCurrency(next: DisplayCurrency): void {
		currency = next;
		hapticSelect();
	}

	function orderErrorMessage(err: unknown): string {
		if (err instanceof ApiError) {
			switch (err.detail) {
				case 'not_organizer':
					return 'Оплатить тариф комнаты может только её организатор. Попросите организатора расширить лимит.';
				case 'pending_order_exists':
					return 'У вас уже есть неоплаченный заказ по этой комнате — завершите его первым.';
				case 'already_have_plan':
					return 'Этот тариф уже активен для комнаты.';
				case 'promo_invalid':
					return 'Промокод не принят — проверьте написание или срок действия.';
				case 'free_plan':
					return 'Бесплатный тариф не нужно оплачивать.';
				case 'downgrade_not_supported':
					return 'Понизить тариф нельзя — выберите тариф выше текущего.';
				case 'unknown_plan_code':
					return 'Неизвестный тариф — обновите страницу и попробуйте ещё раз.';
				case 'provider_not_configured':
					return 'Платёжный провайдер ещё не подключён на этом сервере — попробуйте позже.';
				case 'room_not_found':
					return 'Комната не найдена.';
			}
		}
		return 'Сервис недоступен — проверьте соединение и попробуйте ещё раз.';
	}

	async function buyPlan(planCode: PlanCode): Promise<void> {
		if (purchasing !== null) return;
		purchasing = planCode;
		orderError = null;
		orderNote = null;
		try {
			const order = await api.billing.createOrder({
				room_code: roomCode,
				plan_code: planCode,
				promo_code: promo.trim() === '' ? undefined : promo.trim()
			});
			if (order.status === 'paid') {
				// 100% promo grant: the plan is applied in the same transaction.
				hapticNotification('success');
				onRoomPaid();
				onClose();
				return;
			}
			if (order.payment_url === null) {
				orderError = 'Заказ создан без ссылки на оплату — попробуйте ещё раз.';
				return;
			}
			const opened = await openExternalLink(order.payment_url);
			orderNote = opened
				? 'Страница оплаты открыта. Завершите платёж и нажмите «Я оплатил».'
				: 'Не удалось открыть страницу оплаты — проверьте блокировщик всплывающих окон.';
			hapticSelect();
		} catch (err) {
			orderError = orderErrorMessage(err);
			hapticNotification('error');
		} finally {
			purchasing = null;
		}
	}

	function confirmPaid(): void {
		hapticSelect();
		onRoomPaid();
	}
</script>

<div class="fixed inset-0 z-50 flex items-end justify-center sm:items-center sm:p-4">
	<button
		type="button"
		class="absolute inset-0 bg-base/80 backdrop-blur-sm"
		aria-label="Закрыть тарифы"
		onclick={onClose}
	></button>
	<div
		bind:this={dialogEl}
		role="dialog"
		aria-modal="true"
		aria-label="Тарифы комнаты"
		tabindex="-1"
		class="relative max-h-[88dvh] w-full overflow-y-auto rounded-t-card border border-subtle bg-surface sm:max-w-[480px] sm:rounded-card"
	>
		<header class="flex items-start justify-between gap-3 p-4 pb-0 sm:p-6 sm:pb-0">
			<div class="flex items-center gap-3">
				<span class="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-pill bg-gold/15 text-gold ring-1 ring-gold/40">
					<Sparkles size={20} aria-hidden="true" />
				</span>
				<div>
					<h2 class="text-base font-extrabold text-primary">Тариф комнаты</h2>
					<p class="text-xs text-secondary">
						{feature !== null ? `нужно для комнаты: ${feature}` : 'лимиты участников и правила Купидона'}
					</p>
				</div>
			</div>
			<button
				type="button"
				onclick={onClose}
				aria-label="Закрыть"
				class="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-pill border border-subtle bg-elevated text-secondary transition-colors duration-200 hover:text-primary"
			>
				<X size={18} aria-hidden="true" />
			</button>
		</header>

		<div class="flex flex-col gap-4 p-4 pt-4 sm:p-6 sm:pt-4">
			<!-- Display-currency toggle (owner directive: RUB/BYN/KZT, approximate). -->
			<div class="flex flex-col gap-2">
				<div class="flex gap-2" role="group" aria-label="Валюта отображения">
					{#each CURRENCIES as cur (cur.value)}
						<button
							type="button"
							onclick={() => pickCurrency(cur.value)}
							aria-pressed={currency === cur.value}
							class="mono flex-1 rounded-btn border px-2 py-1.5 text-xs font-bold transition-colors duration-200 {currency === cur.value
								? 'border-accent bg-accent/10 text-primary'
								: 'border-subtle bg-elevated text-secondary hover:text-primary'}"
						>
							{cur.label}
						</button>
					{/each}
				</div>
				{#if currency !== 'RUB'}
					<p class="text-[11px] text-secondary">Ориентировочный пересчёт. Списание в ₽.</p>
				{/if}
			</div>

			<ul class="flex flex-col gap-3">
				{#each PLANS as plan (plan.code)}
					{@const isCurrent = plan.code === currentPlan}
					{@const isBelow = plan.priceRub < currentPrice}
					{@const upgradeCharge = Math.max(0, plan.priceRub - currentPrice)}
					{@const isFree = plan.priceRub === 0}
					<li
						class="flex flex-col gap-3 rounded-card border p-4 {highlightPlan === plan.code
							? 'border-gold ring-2 ring-gold/60'
							: 'border-subtle'} bg-elevated"
					>
						<div class="flex flex-wrap items-baseline justify-between gap-2">
							<h3 class="text-sm font-extrabold text-primary">
								{plan.label}
								{#if isCurrent}
									<span class="ml-1.5 inline-flex items-center gap-1 rounded-pill bg-success/15 px-2 py-0.5 text-[10px] font-bold text-success ring-1 ring-success/40">
										<Check size={10} aria-hidden="true" />
										текущий
									</span>
								{/if}
								{#if highlightPlan === plan.code}
									<span class="ml-1.5 inline-flex items-center gap-1 rounded-pill bg-gold/15 px-2 py-0.5 text-[10px] font-bold text-gold ring-1 ring-gold/40">
										нужно для комнаты
									</span>
								{/if}
							</h3>
							<span class="mono text-sm font-bold text-primary">
								{#if isFree}
									0 ₽
								{:else}
									{formatPlanPrice(plan.priceRub, currency)}
								{/if}
							</span>
						</div>
						<p class="text-xs leading-5 text-secondary">{plan.feature}</p>

						{#if !isCurrent && !isFree}
							{#if isBelow}
								<button
									type="button"
									disabled
									title="Понизить тариф нельзя — комната уже на тарифе выше"
									class="inline-flex cursor-not-allowed items-center justify-center gap-2 rounded-btn border border-subtle bg-surface px-4 py-2 text-sm font-bold text-secondary opacity-60"
								>
									Ниже текущего тарифа
								</button>
							{:else}
								<div class="flex flex-col gap-2">
									<button
										type="button"
										onclick={() => void buyPlan(plan.code)}
										disabled={purchasing !== null}
										class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent disabled:opacity-50"
									>
										{#if purchasing === plan.code}
											<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
											Создаём заказ…
										{:else}
											<CreditCard size={16} aria-hidden="true" />
											{#if upgradeCharge < plan.priceRub}
												Доплата {formatPlanPrice(upgradeCharge, currency)}
											{:else}
												Оплатить {formatPlanPrice(plan.priceRub, currency)}
											{/if}
										{/if}
									</button>
									{#if upgradeCharge < plan.priceRub}
										<p class="text-[11px] text-secondary">
											Полный тариф — {formatPlanPrice(plan.priceRub, currency)}; комната уже оплачена
											до {formatPlanPrice(currentPrice, currency)}, платите разницу.
										</p>
									{/if}
								</div>
							{/if}
						{:else if isFree && !isCurrent}
							<p class="text-[11px] text-secondary">Базовый тариф — доступен только при создании комнаты.</p>
						{/if}
					</li>
				{/each}
			</ul>

			<div class="flex flex-col gap-2">
				<label for="upgrade-promo" class="flex items-center gap-1.5 text-xs font-bold text-secondary">
					<Tag size={14} aria-hidden="true" />
					Промокод (необязательно)
				</label>
				<input
					id="upgrade-promo"
					bind:value={promo}
					autocomplete="off"
					spellcheck="false"
					placeholder="НОВЫЙГОД"
					class="mono w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
				/>
				<p class="text-[11px] text-secondary">
					Промокод применяется к оплате при оформлении заказа.
				</p>
			</div>

			<p class="text-xs font-bold text-secondary">Способы оплаты: СБП / Мир / Белкарт-Мир / Крипта</p>

			{#if orderNote}
				<div class="rounded-input border border-gold/40 bg-gold/10 px-3 py-2">
					<p class="text-xs leading-5 text-primary">{orderNote}</p>
					<button
						type="button"
						onclick={confirmPaid}
						class="mt-2 inline-flex items-center gap-1.5 rounded-btn bg-accent px-3 py-1.5 text-xs font-bold text-on-accent"
					>
						<BadgeCheck size={14} aria-hidden="true" />
						Я оплатил — обновить комнату
					</button>
				</div>
			{/if}
			{#if orderError}
				<p role="alert" class="rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
					{orderError}
				</p>
			{/if}
		</div>
	</div>
</div>
