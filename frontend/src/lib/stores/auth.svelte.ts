/**
 * Auth store (Svelte 5 runes).
 *
 * Telegram Mini App: auto-login on init — initData → POST /auth/telegram →
 * the body JWT is kept in memory (api.ts) and hydrates /auth/me.
 * Regular browsers: the store stays anonymous and the layout offers the
 * minimal web-guest form (POST /auth/web-guest). The full pages arrive in
 * Stage 13; this store + its hooks are the Stage 12 surface.
 */

import { api, setApiToken, type User } from '$lib/api';
import { initTelegram } from '$lib/telegram';

export type AuthKind = 'init' | 'telegram' | 'guest' | 'anonymous';
export type AuthPhase = 'init' | 'loading' | 'ready' | 'error';

class AuthStore {
	user = $state<User | null>(null);
	kind = $state<AuthKind>('init');
	phase = $state<AuthPhase>('init');
	/** Machine-readable failure key (ApiError.detail) for the minimal UI. */
	error = $state<string | null>(null);

	get authenticated(): boolean {
		return this.user !== null;
	}

	/** Called once from +layout.svelte: Telegram auto-login or guest fallback. */
	async init(): Promise<void> {
		this.phase = 'loading';
		try {
			const telegram = await initTelegram();
			if (telegram !== null) {
				const { token } = await api.auth.telegram(telegram.initData);
				setApiToken(token);
				this.user = await api.auth.me();
				this.kind = 'telegram';
			} else {
				this.kind = 'anonymous';
			}
			this.phase = 'ready';
		} catch (err) {
			// A failed Telegram login (e.g. 401 invalid_init_data) must not
			// brick the app: fall back to the web-guest UI.
			this.kind = 'anonymous';
			this.error = err instanceof Error ? err.message : 'auth_failed';
			this.phase = 'error';
		}
	}

	/** POST /auth/web-guest with a display name (minimal form in +layout). */
	async loginGuest(displayName: string, email?: string): Promise<void> {
		this.phase = 'loading';
		this.error = null;
		try {
			const { token } = await api.auth.webGuest(displayName, email);
			setApiToken(token);
			this.user = await api.auth.me();
			this.kind = 'guest';
			this.phase = 'ready';
		} catch (err) {
			this.error = err instanceof Error ? err.message : 'auth_failed';
			this.phase = 'error';
			throw err; // the form renders auth.error
		}
	}

	/**
	 * Stage 17: rehydrate the session after a recovery-link redeem — the
	 * backend already set the HttpOnly cookie; the in-memory Bearer token
	 * and the user card are filled from the body token + /auth/me.
	 */
	async restore(token: string): Promise<void> {
		setApiToken(token);
		this.kind = 'guest';
		try {
			this.user = await api.auth.me();
			this.phase = 'ready';
			this.error = null;
		} catch (err) {
			this.error = err instanceof Error ? err.message : 'auth_failed';
			this.phase = 'error';
		}
	}

	/**
	 * Clears the in-memory token only. The HttpOnly cookie is the backend's
	 * concern (rotation/logout endpoint is out of Stage 12 scope).
	 */
	logout(): void {
		setApiToken(null);
		this.user = null;
		this.kind = 'anonymous';
		this.error = null;
		this.phase = 'ready';
	}
}

export const auth = new AuthStore();
