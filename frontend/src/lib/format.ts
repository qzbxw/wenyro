/**
 * Display formatting helpers. Money and codes are the mono-font cases of
 * the design system (app.css: JetBrains Mono for amounts/codes).
 */

const rubFormatter = new Intl.NumberFormat('ru-RU');

/** `1500` → `"1 500 ₽"` (non-breaking narrow spaces per ru-RU locale). */
export function formatRub(value: number): string {
	return `${rubFormatter.format(value)} ₽`;
}
