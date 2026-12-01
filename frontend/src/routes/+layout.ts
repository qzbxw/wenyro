// Stage 12 documented choice: CLIENT-ONLY rendering. The app is a Telegram
// Mini App / PWA: canvas snow, localStorage-backed stores and the
// browser-only Telegram SDK dominate the shell, so SSR would buy nothing
// but window guards. adapter-node still serves the build on :3000 (Caddy
// proxies to it); the shell hydrates instantly.
export const ssr = false;

// No static prerender either: routes stay dynamic until Stage 13+ decides.
export const prerender = false;
