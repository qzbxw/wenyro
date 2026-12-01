# Wenyro frontend

SvelteKit 2 + Svelte 5 (runes) scaffold for the Wenyro Secret Santa app:
strict token design system (4 themes), snow canvas, PWA and Telegram Mini
App auto-login. Stage 12 scope — pages arrive in later stages.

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
  `{ "ideas": [...] }` envelope, 402 (`required_plan`), 409 with string OR
  object `detail`, 429 (`retry_after_seconds`) and FastAPI 422 shapes.

## Deploy

`frontend/Dockerfile` (node:22-slim, multi-stage) runs `node build` on
PORT 3000 — the Caddyfile production block already routes to
`frontend:3000`. In dev, the Vite proxy forwards `/api`, `/uploads`, `/ws`
to the backend on `localhost:8000`.
