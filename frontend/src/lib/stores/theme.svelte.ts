/**
 * Theme store (Svelte 5 runes). Four presets, persisted in localStorage,
 * applied as `data-theme` on <html>. The product default is midnight_velvet
 * (AMOLED dark — brief 0.1); a saved preference always wins.
 */

import { browser } from '$app/environment';

export const THEMES = ['midnight_velvet', 'frosted_porcelain', 'nordic_pine', 'cupid_rose'] as const;

export type ThemeName = (typeof THEMES)[number];

export const DEFAULT_THEME: ThemeName = 'midnight_velvet';

const STORAGE_KEY = 'wenyro_theme';

function readStoredTheme(): ThemeName {
	if (!browser) return DEFAULT_THEME;
	const stored = localStorage.getItem(STORAGE_KEY);
	// Unknown/corrupt values fall back to the default, never to a crash.
	return THEMES.includes(stored as ThemeName) ? (stored as ThemeName) : DEFAULT_THEME;
}

class ThemeStore {
	current = $state<ThemeName>(readStoredTheme());

	constructor() {
		this.apply();
	}

	set(next: ThemeName): void {
		this.current = next;
		if (browser) localStorage.setItem(STORAGE_KEY, next);
		this.apply();
	}

	cycle(): void {
		const index = THEMES.indexOf(this.current);
		this.set(THEMES[(index + 1) % THEMES.length]);
	}

	/** <html data-theme=...> — every CSS variable in app.css keys off this. */
	private apply(): void {
		if (!browser) return;
		document.documentElement.dataset.theme = this.current;
	}
}

export const theme = new ThemeStore();
