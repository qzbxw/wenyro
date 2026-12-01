/**
 * Snow store (Svelte 5 runes). ON by default, persisted in localStorage;
 * the canvas itself (SnowCanvas.svelte) additionally pauses on
 * prefers-reduced-motion and hidden tabs.
 */

import { browser } from '$app/environment';

const STORAGE_KEY = 'wenyro_snow';

function readStoredEnabled(): boolean {
	if (!browser) return true;
	// Snow is ON by default: only the explicit "0" disables it.
	return localStorage.getItem(STORAGE_KEY) !== '0';
}

class SnowStore {
	enabled = $state<boolean>(readStoredEnabled());

	toggle(): void {
		this.setEnabled(!this.enabled);
	}

	setEnabled(next: boolean): void {
		this.enabled = next;
		if (browser) localStorage.setItem(STORAGE_KEY, next ? '1' : '0');
	}
}

export const snow = new SnowStore();
