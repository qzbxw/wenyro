/**
 * Build-time public configuration (Vite `VITE_*` variables, `.env`).
 *
 * The Telegram deep link for account linking is
 * `https://t.me/<bot>?start=link_<token>` — the link-token endpoint returns
 * only the token, never the bot username, and the frontend has no other
 * way to learn it. Mirror the backend's BOT_USERNAME into
 * `VITE_BOT_USERNAME` (see `.env.example`; default `wenyro_bot`).
 */

const rawBotUsername = import.meta.env.VITE_BOT_USERNAME as string | undefined;

/** Telegram bot username without the leading @ (never empty). */
export const BOT_USERNAME: string = rawBotUsername?.trim() || 'wenyro_bot';
