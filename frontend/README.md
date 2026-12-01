# Wenyro frontend

SvelteKit 2 + Svelte 5 (runes) app for the Wenyro Secret Santa service:
strict token design system (4 themes), snow canvas, PWA, Telegram Mini App
auto-login. Stage 13 adds the main page, `/ai-gifts`, the `/me` profile and
the compliance footer with `/legal/*` pages.

## Stack

- SvelteKit 2 (`@sveltejs/adapter-node`, port 3000) + Svelte 5 runes
  (`$state`/`$derived`/`$effect`/`$props`, no store syntax)
- Tailwind CSS v4 via `@tailwindcss/vite`, config-in-CSS (`src/app.css`)
- `lucide-svelte` icons, `@twa-dev/sdk` (guarded dynamic import — the SDK
  reads `window.Telegram.WebApp` unguarded, which crashes regular browsers)
- Self-hosted fonts via `@fontsource` (Plus Jakarta Sans 500–800 + JetBrains
  Mono, Cyrillic included; no runtime Google Fonts requests)

## Commands

```sh
npm run check   # svelte-check — DoD: 0 errors, 0 warnings
npm run build   # adapter-node output in build/ (server + client)
npm run dev     # dev server with /api, /uploads, /ws proxied to :8000
```

## Conventions

- **Colors/radii/fonts**: only the CSS variables in `src/app.css` and the
  Tailwind utilities mapped from them (`bg-surface`, `text-secondary`,
  `border-subtle`, `bg-accent`, `rounded-card`, `font-mono`, …). No literal
  colors anywhere else. The single exception pattern is `SnowCanvas`, which
  reads the `--snow-rgb` token via `getComputedStyle` because a canvas
  fillStyle cannot consume `var()` directly.
- **Auth**: the JWT from the login response body lives in memory only
  (`src/lib/api.ts`) and travels as `Authorization: Bearer`; the WS passes
  it as `?access_token=`. No token ever touches localStorage (theme/snow
  preferences do).
- **Rendering**: `ssr = false` (see `src/routes/+layout.ts` — documented
  Stage 12 choice).
- **API contract**: `src/lib/api.ts` mirrors the backend routes verbatim
  (read from `backend/app/api/v1/*.py` + `schemas/*.py`), including the
  `{ "ideas": [...] }` envelope with server-built `ozon_url`/`wb_url`,
  402 (`required_plan`), 409 with string OR object `detail`, 429
  (`retry_after_seconds`) and FastAPI 422 shapes.
- **My rooms**: the backend has no "my rooms" endpoint, so `/me` lists
  room codes remembered locally (`src/lib/myRooms.svelte.ts`, localStorage;
  recorded on room create/join) with an honest device-local caption. The
  room page (`GET /rooms/{code}`) stays the source of truth for live data.
- **Theme flash**: an inline pre-render script in `src/app.html` applies
  the saved theme before first paint (FOUC fix for the light theme).

## Environment

Build-time public config lives in `.env` (see `.env.example`):

- `VITE_BOT_USERNAME` — the Telegram bot username used to build the
  `/me` account-linking deep link `https://t.me/<bot>?start=link_<token>`.
  The backend's `link-token` response carries only the token, so the
  username must be mirrored here. Default: `wenyro_bot`.

## Deploy

`frontend/Dockerfile` (node:22-slim, multi-stage) runs `node build` on
PORT 3000 — the Caddyfile production block already routes to
`frontend:3000`. In dev, the Vite proxy forwards `/api`, `/uploads`, `/ws`
to the backend on `localhost:8000`.
