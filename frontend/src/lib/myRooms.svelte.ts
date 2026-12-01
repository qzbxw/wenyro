/**
 * My rooms — LOCALLY remembered room codes (documented Stage 13 compromise).
 *
 * The backend has NO "my rooms" endpoint (rooms.py exposes
 * create/get/join/constraints/draw/assignment — never a list by user), and
 * GET /auth/me returns only the profile payload. Instead of inventing an
 * endpoint, the frontend remembers room codes in localStorage:
 *
 * - `remember()` is called right after a successful POST /rooms (main
 *   page, with the device-local organizer flag) and by the room page after
 *   a successful join (Stage 14).
 * - The /me profile lists these codes with an honest caption — they are
 *   device-local and are NOT restored on other devices/browsers.
 *
 * The room page (GET /rooms/{code}) stays the source of truth for live
 * title/status; the stored snapshot is only a fallback display value.
 */

import { browser } from '$app/environment';

const STORAGE_KEY = 'wenyro_my_rooms';
/** Cap so years of usage cannot grow localStorage unbounded. */
const MAX_ROOMS = 50;

export interface MyRoomRef {
	code: string;
	/** Snapshot of the room title at remember-time (display fallback). */
	title: string;
	/** ISO timestamp of when the room was remembered. */
	addedAt: string;
	/**
	 * Device-local evidence that THIS device created the room (the creator
	 * is its organizer). Not authoritative — organizer-only API calls are
	 * the real check — but it avoids a needless 403 probe for the common
	 * case. Rooms joined by code remember false.
	 */
	organizer: boolean;
}

function readStored(): MyRoomRef[] {
	if (!browser) return [];
	try {
		const raw = localStorage.getItem(STORAGE_KEY);
		if (!raw) return [];
		const parsed: unknown = JSON.parse(raw);
		if (!Array.isArray(parsed)) return [];
		return parsed.filter(
			(entry): entry is MyRoomRef =>
				typeof entry === 'object' &&
				entry !== null &&
				typeof (entry as MyRoomRef).code === 'string' &&
				typeof (entry as MyRoomRef).title === 'string'
		);
	} catch {
		// Corrupt/missing storage: start empty rather than crash.
		return [];
	}
}

function persist(rooms: MyRoomRef[]): void {
	if (!browser) return;
	try {
		localStorage.setItem(STORAGE_KEY, JSON.stringify(rooms));
	} catch {
		// Storage full/blocked: the list simply won't survive reloads.
	}
}

class MyRoomsStore {
	rooms = $state<MyRoomRef[]>(readStored());

	/** Add (or refresh) a code, newest first, deduped by code. */
	remember(code: string, title: string, organizer = false): void {
		const snapshot = title || code;
		this.rooms = [
			{ code, title: snapshot, addedAt: new Date().toISOString(), organizer },
			...this.rooms.filter((room) => room.code !== code)
		].slice(0, MAX_ROOMS);
		persist(this.rooms);
	}

	/** Drop one code from THIS device's list (the room itself is untouched). */
	forget(code: string): void {
		this.rooms = this.rooms.filter((room) => room.code !== code);
		persist(this.rooms);
	}

	has(code: string): boolean {
		return this.rooms.some((room) => room.code === code);
	}

	/** Device-local creator evidence (see MyRoomRef.organizer). */
	isOrganizer(code: string): boolean {
		return this.rooms.some((room) => room.code === code && room.organizer);
	}
}

export const myRooms = new MyRoomsStore();
