import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

const BACKEND_DEV_ORIGIN = 'http://localhost:8000';

export default defineConfig({
	plugins: [tailwindcss(), sveltekit()],
	server: {
		proxy: {
			// Dev-only convenience: in production Caddy owns this routing
			// (wenyro.com: /api/*, /ws/*, /uploads -> app:8000, rest -> frontend:3000).
			'/api': BACKEND_DEV_ORIGIN,
			'/uploads': BACKEND_DEV_ORIGIN,
			'/ws': { target: BACKEND_DEV_ORIGIN, ws: true }
		}
	}
});
