// See https://svelte.dev/docs/kit/types#app.d.ts for the App namespace.

/** The Telegram WebApp bridge instance (typed via @twa-dev/sdk). */
export type TelegramWebApp = typeof import('@twa-dev/sdk')['default'];

declare global {
	namespace App {
		// interface Error {}
		// interface Locals {}
		// interface PageData {}
		// interface PageState {}
		// interface Platform {}
	}

	/**
	 * `telegram-web-app.js` is injected by Telegram clients into Mini App
	 * frames — the script tag never ships with the app itself, so this is
	 * optional on `Window`. @twa-dev/sdk reads exactly this global
	 * (dist/sdk.js), unguarded — hence the guarded dynamic import in
	 * $lib/telegram.
	 */
	interface Window {
		Telegram?: { WebApp: TelegramWebApp };
	}
}

export {};
