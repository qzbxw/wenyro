/**
 * Telegram Mini App bridge (@twa-dev/sdk).
 *
 * The SDK reads `window.Telegram.WebApp` at module scope UNGUARDED
 * (dist/sdk.js), and that global only exists inside Telegram's Mini App
 * iframe — a static import would crash every regular browser visit. So the
 * package is loaded through a guarded dynamic import that first checks for
 * the injected global, and every helper degrades to a no-op outside
 * Telegram.
 */

import { browser } from '$app/environment';
import type { TelegramWebApp } from '../app.d';

let webApp: TelegramWebApp | null = null;
let resolved = false;

async function loadWebApp(): Promise<TelegramWebApp | null> {
	if (!browser) return null;
	if (resolved) return webApp;
	resolved = true;
	// Only Telegram clients have the injected script; never touch the SDK
	// elsewhere so plain browsers stay crash-free.
	if (!window.Telegram?.WebApp) return null;
	const sdk = await import('@twa-dev/sdk');
	webApp = sdk.default;
	return webApp;
}

export interface TelegramContext {
	/** Signed initData — POST /api/v1/auth/telegram {init_data}. */
	initData: string;
	platform: string;
}

/**
 * Detect the Mini App, signal readiness and expand to full height.
 * Returns null outside Telegram (the web-guest path takes over in the
 * auth store).
 */
export async function initTelegram(): Promise<TelegramContext | null> {
	const app = await loadWebApp();
	if (!app || !app.initData) return null;
	app.ready();
	app.expand();
	return { initData: app.initData, platform: app.platform };
}

// --- HapticFeedback wrappers (brief: tactile response utility) --------------

export type HapticImpactStyle = 'light' | 'medium' | 'heavy' | 'rigid' | 'soft';
export type HapticNotificationType = 'error' | 'success' | 'warning';

export function hapticImpact(style: HapticImpactStyle = 'medium'): void {
	webApp?.HapticFeedback?.impactOccurred(style);
}

export function hapticNotification(type: HapticNotificationType): void {
	webApp?.HapticFeedback?.notificationOccurred(type);
}

/** For small state toggles (theme/snow switches). */
export function hapticSelect(): void {
	webApp?.HapticFeedback?.selectionChanged();
}

/** True once the Mini App context has been (successfully) resolved. */
export function isTelegramMiniApp(): boolean {
	return webApp !== null;
}

/**
 * Open a t.me URL through the Telegram client (share dialogs included) —
 * returns false outside the Mini App so the caller can fall back.
 */
export async function openTelegramLink(url: string): Promise<boolean> {
	const app = await loadWebApp();
	if (!app) return false;
	app.openTelegramLink(url);
	return true;
}

/**
 * Open an external (non-t.me) URL — Telegram.WebApp.openLink inside the
 * Mini App, plain window.open otherwise. Returns false only when the
 * popup was blocked (the Mini App path always succeeds).
 */
export async function openExternalLink(url: string): Promise<boolean> {
	const app = await loadWebApp();
	if (app) {
		app.openLink(url);
		return true;
	}
	return window.open(url, '_blank', 'noopener') !== null;
}
