<script lang="ts">
	/**
	 * /pricing — the public tariff page (Stage 17, Cashera compliance).
	 *
	 * Prices 1:1 with the backend matrix (lib/plans.ts mirrors
	 * base.py PLAN_LIMITS — the backend exposes no plan-list endpoint).
	 * The RUB/BYN/KZT toggle is DISPLAY ONLY: only ₽ is ever billed,
	 * BYN/KZT recalculate to whole units with «≈» (formatPlanPrice).
	 * Payment buttons go to /checkout?plan=<code> — NO billing call is
	 * ever made from this page, and the free plan just links home.
	 */

	import { goto } from '$app/navigation';
	import { formatPlanPrice, PLANS, type DisplayCurrency } from '$lib/plans';
	import { hapticSelect } from '$lib/telegram';
	import { Check } from 'lucide-svelte';

	const CURRENCIES: Array<{ value: DisplayCurrency; label: string }> = [
		{ value: 'RUB', label: '₽ RUB' },
		{ value: 'BYN', label: 'Br BYN' },
		{ value: 'KZT', label: '₸ KZT' }
	];

	let currency = $state<DisplayCurrency>('RUB');

	function pickCurrency(next: DisplayCurrency): void {
		currency = next;
		hapticSelect();
	}

	function openCheckout(planCode: string): void {
		void goto(`/checkout?plan=${planCode}`);
	}
</script>

<svelte:head>
	<title>Тарифы Wenyro — цены на Тайного Санту для компаний</title>
	<meta
		name="description"
		content="Тарифы Wenyro: бесплатный до 10 участников, Cupid+ за 249 ₽, комнаты до 500 участников. Оплата картой МИР, СБП, SberPay, T-Pay."
	/>
</svelte:head>

<div class="stagger space-y-6">
	<section class="rounded-card border border-subtle bg-surface p-6">
		<h1 class="text-2xl font-extrabold text-primary">Тарифы</h1>
		<p class="mt-2 max-w-prose text-sm leading-6 text-secondary">
			Списание всегда в рублях, один раз за апгрейд комнаты — без подписок
			и автоплатежей. Цены в других валютах — только для ориентира.
		</p>
		<div class="mt-4 flex gap-2" role="group" aria-label="Валюта отображения">
			{#each CURRENCIES as cur (cur.value)}
				<button
					type="button"
					onclick={() => pickCurrency(cur.value)}
					aria-pressed={currency === cur.value}
					class="mono flex-1 rounded-btn border px-2 py-1.5 text-xs font-bold transition-colors duration-200 {currency ===
					cur.value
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
	</section>

	<ul class="flex flex-col gap-3">
		{#each PLANS as plan (plan.code)}
			{@const isFree = plan.priceRub === 0}
			<li class="flex flex-col gap-3 rounded-card border border-subtle bg-elevated p-4">
				<div class="flex flex-wrap items-baseline justify-between gap-2">
					<h2 class="text-sm font-extrabold text-primary">{plan.label}</h2>
					<span class="mono text-sm font-bold text-primary">
						{formatPlanPrice(plan.priceRub, currency)}
					</span>
				</div>
				<p class="flex items-start gap-2 text-xs leading-5 text-secondary">
					<Check size={14} class="mt-0.5 shrink-0 text-success" aria-hidden="true" />
					<span>{plan.feature}</span>
				</p>
				{#if isFree}
					<a
						href="/"
						class="inline-flex items-center justify-center rounded-btn border border-subtle bg-surface px-4 py-2 text-sm font-bold text-primary transition-colors duration-200 hover:border-accent"
					>
						Создать комнату
					</a>
				{:else}
					<button
						type="button"
						onclick={() => openCheckout(plan.code)}
						class="inline-flex items-center justify-center rounded-btn bg-accent px-4 py-2 text-sm font-bold text-on-accent"
					>
						Выбрать и оплатить
					</button>
				{/if}
			</li>
		{/each}
	</ul>

	<section class="rounded-card border border-subtle bg-surface p-6">
		<h2 class="text-sm font-bold uppercase tracking-widest text-secondary">Как это работает</h2>
		<p class="mt-2 text-xs leading-5 text-secondary">
			Тариф покупается для одной комнаты и действует весь её сезон. Способы
			оплаты: СБП / QR / SberPay / T-Pay / карты МИР. Возврат — по правилам
			на странице «Возврат», вопросы — support@wenyro.com.
		</p>
	</section>
</div>
