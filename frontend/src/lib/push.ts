/**
 * Web Push glue (Stage 12): service-worker registration + VAPID subscribe.
 * The UI for the push state arrives in later stages — this module is the
 * callable surface.
 *
 * Contract (backend/app/api/v1/push.py):
 * - GET /api/v1/push/vapid-key → {"public_key": "..."} — "" means push is
 *   disabled server-side and subscription must be skipped.
 * - POST /api/v1/push/subscribe with {endpoint, keys:{p256dh, auth}}.
 * - The service worker (static/sw.js) shows {"title","body","url"} payloads.
 */

import { api } from './api';

/** Register static/sw.js; returns null when SWs are unsupported/blocked. */
export async function registerServiceWorker(): Promise<ServiceWorkerRegistration | null> {
	if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return null;
	try {
		return await navigator.serviceWorker.register('/sw.js');
	} catch {
		return null; // e.g. no secure context — the app works without the SW.
	}
}

export async function getVapidKey(): Promise<string> {
	return (await api.push.vapidKey()).public_key;
}

function urlBase64ToUint8Array(base64: string): Uint8Array<ArrayBuffer> {
	const padding = '='.repeat((4 - (base64.length % 4)) % 4);
	const normalized = (base64 + padding).replace(/-/g, '+').replace(/_/g, '/');
	const binary = atob(normalized);
	const bytes = new Uint8Array(binary.length);
	for (let i = 0; i < binary.length; i += 1) {
		bytes[i] = binary.charCodeAt(i);
	}
	return bytes;
}

export interface PushSubscriptionResult {
	subscribed: boolean;
	/** False when the backend has no VAPID key configured (push disabled). */
	available: boolean;
}

/**
 * Subscribe to Web Push and persist the subscription via the API.
 * Returns {available: false} when the backend reports push disabled —
 * the caller keeps the UI in the "push недоступен" state.
 */
export async function subscribeToPush(): Promise<PushSubscriptionResult> {
	const vapidKey = await getVapidKey();
	if (!vapidKey) return { subscribed: false, available: false };

	const registration = await navigator.serviceWorker.ready;
	let subscription = await registration.pushManager.getSubscription();
	if (subscription === null) {
		subscription = await registration.pushManager.subscribe({
			userVisibleOnly: true,
			applicationServerKey: urlBase64ToUint8Array(vapidKey)
		});
	}

	const json = subscription.toJSON();
	const endpoint = json.endpoint;
	const p256dh = json.keys?.p256dh;
	const auth = json.keys?.auth;
	if (!endpoint || !p256dh || !auth) {
		throw new Error('incomplete push subscription payload');
	}
	await api.push.subscribe({ endpoint, keys: { p256dh, auth } });
	return { subscribed: true, available: true };
}

/** Remove the caller's own subscription row (404 → subscription_not_found). */
export async function unsubscribeFromPush(endpoint: string): Promise<void> {
	await api.push.unsubscribe(endpoint);
}
