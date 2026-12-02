<script lang="ts">
	/**
	 * UpgradeModal — room tariff comparison (owner directives).
	 *
	 * Stage 17 CHANGE: the modal no longer calls create-order itself. Every
	 * payment button routes to the PUBLIC checkout page —
	 * `/checkout?plan=<code>&room=<code>` (router.goto on the open web;
	 * inside the Telegram Mini App the URL opens in the external browser
	 * via Telegram.WebApp.openLink, using the telegram.ts helper). The
	 * checkout owns the session step, the promo field and the
	 * not-configured/unavailable order-status screen; the promo input that
	 * used to live here is gone (no dead code left behind).
	 *
	 * Charge math note: create-order is upgrade-only — for a room already on
	 * a paid plan the checkout shows the difference (promo-preview applies
	 * the same target - current math as this modal did).
	 */

	import { goto } from '$app/navigation';
	import type { PlanCode } from '$lib/api';
	import { focusFirstIn, handleTabTrap } from '$lib/focus';
	import { formatPlanPrice, PLANS, type DisplayCurrency } from '$lib/plans';
	import { openExternalLink, hapticSelect } from '$lib/telegram';
	import { Check, X } from 'lucide-svelte';

	type Props = {
		roomCode: string;
		currentPlan: PlanCode;
		/** 402 required_plan — highlighted with «нужно для комнаты». */
		highlightPlan?: PlanCode | null;
		/** Which gate opened the modal (e.g. «лимит участников», «сводные пары»). */
		feature?: string | null;
		onClose: () => void;
		/** Unused since Stage 17 (checkout owns the flow); kept for callers. */
		onRoomPaid?: () => void;
	};

	let { roomCode, currentPlan, highlightPlan = null, feature = null, onClose, onRoomPaid }: Props =
		$props();

	const CURRENCIES: Array<{ value: DisplayCurrency; label: string }> = [
		{ value: 'RUB', label: '₽ RUB' },
		{ value: 'BYN', label: 'Br BYN' },
		{ value: 'KZT', label: '₸ KZT' }
	];

	let currency = $state<DisplayCurrency>('RUB');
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

	/** Route to the public checkout; Telegram Mini App → the external browser. */
	async function checkout(planCode: PlanCode): Promise<void> {
		const path = `/checkout?plan=${planCode}&room=${roomCode}`;
		if (window.Telegram?.WebApp) {
			await openExternalLink(`https://wenyro.com${path}`);
			return;
		}
		await goto(path);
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
		class="relative flex max-h-[88dvh] w-full flex-col overflow-hidden rounded-t-card border border-subtle bg-surface sm:max-w-[480px] sm:rounded-card"
	>
		<!-- Sticky header (owner directive): title + currency toggle + close stay
		     visible on mobile while the tariff list scrolls underneath. -->
		<header class="sticky top-0 z-10 shrink-0 border-b border-subtle bg-surface p-4 sm:p-6">
			<div class="flex items-start justify-between gap-3">
				<div>
					<h2 class="text-base font-extrabold text-primary">Тариф комнаты</h2>
					<p class="text-xs text-secondary">
						{feature !== null ? `нужно для комнаты: ${feature}` : 'лимиты участников и правила Купидона'}
					</p>
				</div>
				<button
					type="button"
					onclick={onClose}
					aria-label="Закрыть"
					class="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-pill border border-subtle bg-elevated text-secondary transition-colors duration-200 hover:text-primary"
				>
					<X size={18} aria-hidden="true" />
				</button>
			</div>
			<!-- Display-currency toggle (owner directive: RUB/BYN/KZT, approximate). -->
			<div class="mt-3 flex gap-2" role="group" aria-label="Валюта отображения">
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
				<p class="mt-2 text-[11px] text-secondary">Ориентировочный пересчёт. Списание в ₽.</p>
			{/if}
		</header>

		<div class="flex flex-col gap-4 overflow-y-auto p-4 sm:p-6 sm:pt-4">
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
								<button
									type="button"
									onclick={() => void checkout(plan.code)}
									class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent"
								>
									{#if upgradeCharge < plan.priceRub}
										Доплата {formatPlanPrice(upgradeCharge, currency)}
									{:else}
										Оплатить {formatPlanPrice(plan.priceRub, currency)}
									{/if}
								</button>
								{#if upgradeCharge < plan.priceRub}
									<p class="text-[11px] text-secondary">
										Полный тариф — {formatPlanPrice(plan.priceRub, currency)}; комната уже оплачена
										до {formatPlanPrice(currentPrice, currency)}, платите разницу.
									</p>
								{/if}
							{/if}
						{:else if isFree && !isCurrent}
							<p class="text-[11px] text-secondary">Базовый тариф — доступен только при создании комнаты.</p>
						{/if}
					</li>
				{/each}
			</ul>

			<p class="text-xs font-bold text-secondary">Способы оплаты: СБП / QR / SberPay / T-Pay / карты МИР</p>
			<p class="text-[11px] text-secondary">
				Оформление — на публичной странице тарифов: там промокод, чек и согласие с условиями.
			</p>
		</div>
	</div>
</div>
