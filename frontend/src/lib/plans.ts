/**
 * Tariff catalog — the frontend's mirror of the backend price matrix.
 *
 * The backend exposes NO "list plans" endpoint (billing.py has only
 * create-order + webhooks), so the catalog is embedded here exactly like
 * api.ts embeds the backend's route shapes: values were read from
 * backend/app/services/payments/base.py (PLAN_LIMITS) and must be kept in
 * sync manually. Every number below is verified against that file, never
 * typed from memory:
 *
 *   free           (0 ₽,    10 participants)
 *   cupid_plus   (249 ₽,    10)
 *   team_25      (690 ₽,    25)
 *   office_60   (1490 ₽,    60)
 *   corp_unlimited (3490 ₽, 500)
 *
 * Feature lines in the UI are derived from the ACTUAL gates the backend
 * enforces (rooms.py constraints 402s: force needs a paid plan, the free
 * plan allows one exclude per giver; ai.py: 3/day room AI on free vs 30/day
 * paid) — not from marketing copy.
 */

import type { PlanCode } from './api';

export interface PlanInfo {
	code: PlanCode;
	/** Whole rubles — billing accepts integers only (base.py contract). */
	priceRub: number;
	maxParticipants: number;
	label: string;
	/** Honest one-liner shown in the plan card. */
	feature: string;
}

/** PLAN_LIMITS order (PLAN_ORDER in rooms.py / base.py dict order). */
export const PLANS: PlanInfo[] = [
	{
		code: 'free',
		priceRub: 0,
		maxParticipants: 10,
		label: 'Бесплатный',
		feature: 'до 10 участников · один запрет у каждого · без сводных пар · ИИ-Санта 3 подбора в день'
	},
	{
		code: 'cupid_plus',
		priceRub: 249,
		maxParticipants: 10,
		label: 'Cupid+',
		feature: 'правила Купидона: сводите пары, запреты без лимита · ИИ-Санта 30 подборов в день'
	},
	{
		code: 'team_25',
		priceRub: 690,
		maxParticipants: 25,
		label: 'Команда',
		feature: 'до 25 участников · все правила Купидона и лимиты ИИ-Санты из Cupid+'
	},
	{
		code: 'office_60',
		priceRub: 1490,
		maxParticipants: 60,
		label: 'Офис',
		feature: 'до 60 участников · все правила Купидона и лимиты ИИ-Санты из Cupid+'
	},
	{
		code: 'corp_unlimited',
		priceRub: 3490,
		maxParticipants: 500,
		label: 'Корпорация',
		feature: 'до 500 участников · все правила Купидона и лимиты ИИ-Санты из Cupid+'
	}
];

// --- display currency (owner directive, UpgradeModal) -------------------------

export type DisplayCurrency = 'RUB' | 'BYN' | 'KZT';

/**
 * Approximate cross-rates for DISPLAY ONLY — the backend charges in whole
 * rubles; nothing but ₽ is ever billed. Owner directive values. Both
 * recalculations round to WHOLE units and are shown with «≈».
 */
export const CURRENCY_RATES = {
	BYN: 0.034,
	KZT: 5.4
} as const;

const thousands = new Intl.NumberFormat('ru-RU');

/** BYN/KZT → whole numbers with ≈ (owner directive); RUB stays exact (billing). */
export function formatPlanPrice(priceRub: number, currency: DisplayCurrency): string {
	if (currency === 'RUB') return `${thousands.format(priceRub)} ₽`;
	if (currency === 'BYN') {
		return `≈ ${thousands.format(Math.round(priceRub * CURRENCY_RATES.BYN))} Br`;
	}
	return `≈ ${thousands.format(Math.round(priceRub * CURRENCY_RATES.KZT))} ₸`;
}
