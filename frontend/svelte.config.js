import adapter from '@sveltejs/adapter-node';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/** @type {import('@sveltejs/kit').Config} */
const config = {
	preprocess: vitePreprocess(),
	kit: {
		// Caddy reverse-proxies to this container (Caddyfile: frontend:3000).
		// Precompression is off: the edge already does `encode zstd gzip`.
		adapter: adapter({ precompress: false })
	}
};

export default config;
