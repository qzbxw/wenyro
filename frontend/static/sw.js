/* Wenyro service worker — deliberately minimal (Stage 12).
 *
 * Policy:
 * - Hashed build assets (/_app/immutable/*): cache-first.
 * - Other same-origin GETs (shell, routes, icon, manifest): network-first
 *   with a cache fallback so the PWA opens offline.
 * - /api/*, /ws/*, /uploads/*: never touched (pass-through).
 * - Push: backend contract is {"title", "body", "url"} (app/services/notifier.py);
 *   notificationclick focuses an existing window and navigates it to `url`.
 */

const CACHE = 'wenyro-static-v1';
const PRECACHE = ['/', '/manifest.json', '/icon.svg'];

self.addEventListener('install', (event) => {
	event.waitUntil(
		(async () => {
			const cache = await caches.open(CACHE);
			// Best-effort: a missing asset must not block installation.
			await Promise.allSettled(PRECACHE.map((url) => cache.add(url)));
			await self.skipWaiting();
		})()
	);
});

self.addEventListener('activate', (event) => {
	event.waitUntil(
		(async () => {
			const keys = await caches.keys();
			await Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key)));
			await self.clients.claim();
		})()
	);
});

self.addEventListener('fetch', (event) => {
	const request = event.request;
	if (request.method !== 'GET') return;
	const url = new URL(request.url);
	if (url.origin !== self.location.origin) return;
	if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/ws/') || url.pathname.startsWith('/uploads/')) {
		return; // pass-through: never cached
	}
	if (url.pathname.startsWith('/_app/immutable/')) {
		event.respondWith(cacheFirst(request));
		return;
	}
	// /_app/version.json must stay fresh so the client notices new deploys:
	// network-first covers it too.
	event.respondWith(networkFirst(request));
});

async function cacheFirst(request) {
	const cached = await caches.match(request);
	if (cached) return cached;
	const response = await fetch(request);
	if (response.ok) {
		const cache = await caches.open(CACHE);
		await cache.put(request, response.clone());
	}
	return response;
}

async function networkFirst(request) {
	const cache = await caches.open(CACHE);
	try {
		const response = await fetch(request);
		if (response.ok) await cache.put(request, response.clone());
		return response;
	} catch (error) {
		const cached = await cache.match(request);
		if (cached) return cached;
		throw error;
	}
}

self.addEventListener('push', (event) => {
	let payload = {};
	try {
		payload = event.data ? event.data.json() : {};
	} catch {
		payload = {};
	}
	const title = typeof payload.title === 'string' && payload.title ? payload.title : 'Wenyro';
	const body = typeof payload.body === 'string' ? payload.body : '';
	const url =
		typeof payload.url === 'string' && payload.url.startsWith('/')
			? payload.url
			: '/';
	event.waitUntil(
		self.registration.showNotification(title, {
			body,
			icon: '/icon.svg',
			badge: '/icon.svg',
			data: { url }
		})
	);
});

self.addEventListener('notificationclick', (event) => {
	event.notification.close();
	const target = (event.notification.data && event.notification.data.url) || '/';
	event.waitUntil(
		(async () => {
			const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
			for (const client of clients) {
				if ('focus' in client && 'navigate' in client) {
					await client.focus();
					await client.navigate(target);
					return;
				}
			}
			await self.clients.openWindow(target);
		})()
	);
});
