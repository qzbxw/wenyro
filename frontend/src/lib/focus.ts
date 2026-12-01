/**
 * Dialog focus helpers (a11y): initial focus + Tab cycling for the
 * overlay modals (AiConciergeModal, UpgradeModal). Pure DOM, no state.
 */

const FOCUSABLE_SELECTOR =
	'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function focusablesIn(container: HTMLElement | null): HTMLElement[] {
	if (container === null) return [];
	return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
		(el) => el.offsetParent !== null || el === document.activeElement
	);
}

/** Move focus into the dialog: first form control, else the container itself. */
export function focusFirstIn(container: HTMLElement | null): void {
	const focusables = focusablesIn(container);
	(focusables[0] ?? container)?.focus();
}

/**
 * Tab/Shift+Tab inside a dialog — keeps focus cycling within it.
 * Returns true when the event was handled (caller calls preventDefault).
 */
export function handleTabTrap(container: HTMLElement, event: KeyboardEvent): boolean {
	if (event.key !== 'Tab') return false;
	const focusables = focusablesIn(container);
	if (focusables.length === 0) return false;
	const first = focusables[0];
	const last = focusables[focusables.length - 1];
	const active = document.activeElement;
	if (event.shiftKey) {
		if (active === first || active === container || active === document.body) {
			last.focus();
			return true;
		}
	} else if (active === last || active === container || active === document.body) {
		first.focus();
		return true;
	}
	return false;
}
