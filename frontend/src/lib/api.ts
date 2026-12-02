/**
 * Typed client for the Wenyro backend (FastAPI on /api/v1).
 *
 * Every route, response shape and error semantics below is mirrored from the
 * backend sources that were read BEFORE writing this file (Stage 12):
 *
 *   app/api/v1/health.py    — GET /health ({"status","db","redis"}; 503 with
 *                              an OBJECT detail {"status","db","redis"} when degraded)
 *   app/api/v1/auth.py      — POST /auth/telegram, POST /auth/web-guest,
 *                              POST /auth/link-token, GET/PATCH /auth/me
 *   app/api/v1/rooms.py     — POST /rooms, GET /rooms/{code}, join,
 *                              constraints (POST + DELETE-with-body),
 *                              validate-draw, draw, my-assignment,
 *                              PATCH my-status, director-matrix.
 *                              402 {"detail","required_plan"}; 409 detail is
 *                              EITHER a string ("already_joined",
 *                              "room_not_in_lobby", …) OR an OBJECT
 *                              {"code","participant_id","detail"} (draw with
 *                              <3 participants); solver failures are 422
 *                              with the same object shape.
 *   app/api/v1/wishlist.py  — upload-image (multipart), parse-url (soft 200
 *                              {"parsed":false,"reason"} on failure), CRUD.
 *                              413 file_too_large; 415 invalid_image /
 *                              unsupported_media_type.
 *   app/api/v1/chat.py      — GET /rooms/{code}/chats, GET
 *                              /chats/{thread_id}/messages, POST
 *                              /chats/{thread_id}/read. The WS lives on the
 *                              app ROOT (app/main.py): /ws/chat/{thread_id}
 *                              with `access_token` query auth; close codes
 *                              4401/4403/4400; a {"type":"ready"} frame
 *                              arrives after accept.
 *   app/api/v1/ai.py        — POST /ai/suggest (public, 3/day per IP) and
 *                              POST /rooms/{code}/ai-suggest (room, 3/day
 *                              free / 30/day paid). Both answer the envelope
 *                              {"ideas": [...]}; every idea carries the
 *                              server-built ozon_url/wb_url; 429 {"detail":
 *                              "rate_limited","limit","retry_after_seconds"}.
 *   app/api/v1/push.py      — GET /push/vapid-key ("" = push disabled),
 *                              POST /push/subscribe, DELETE /push/subscribe.
 *   app/api/v1/billing.py   — POST /billing/create-order (409
 *                              pending_order_exists / already_have_plan,
 *                              422 unknown_plan_code / free_plan /
 *                              promo_invalid / downgrade_not_supported, 503
 *                              provider_not_configured).
 *   app/schemas/{room,wishlist,billing}.py, app/services/ai_concierge.py
 *   (SuggestInput), app/services/og_parser.py (parse-url fields),
 *   app/core/security.py (COOKIE_NAME wenyro_token, 7-day JWT).
 *
 * Auth model: the backend also sets the `wenyro_token` HttpOnly cookie, but
 * for the Telegram Mini App the JWT is returned in the response BODY. That
 * body token is kept in MEMORY ONLY (never localStorage) and sent as
 * `Authorization: Bearer ...`; the WebSocket passes it via the
 * `access_token` query parameter.
 */

export const API_PREFIX = '/api/v1';

// ---------------------------------------------------------------------------
// In-memory JWT (the HttpOnly cookie stays the web fallback; the Bearer
// header is what the Mini App path relies on).
// ---------------------------------------------------------------------------

let token: string | null = null;

export function setApiToken(next: string | null): void {
	token = next;
}

export function getApiToken(): string | null {
	return token;
}

// ---------------------------------------------------------------------------
// Error model — one typed error for every status the backend can produce.
// ---------------------------------------------------------------------------

export type PlanCode = 'free' | 'cupid_plus' | 'team_25' | 'office_60' | 'corp_unlimited';

/** One FastAPI request-validation failure (422 `{"detail":[{loc,msg,type}]}`). */
export interface ValidationIssue {
	loc: Array<string | number>;
	msg: string;
	type: string;
}

/**
 * Superset view of every error body the backend emits. `detail` is a string
 * for most endpoints, an OBJECT for rooms solver codes and health 503, and an
 * ARRAY of issues for FastAPI request validation.
 */
export interface ErrorBody {
	detail: string | Record<string, unknown> | ValidationIssue[];
	/** Present on 402 tariff gates (rooms.py, plan gates). */
	required_plan?: PlanCode;
	/** Present on 429 AI rate limits (ai.py). */
	limit?: number;
	retry_after_seconds?: number;
}

export class ApiError extends Error {
	readonly status: number;
	readonly body: ErrorBody;
	/**
	 * Machine-readable key: the string `detail` as-is, a structured body's
	 * `code`, or "validation_error" for FastAPI request-validation bodies.
	 * Stable enough for UI branching/i18n.
	 */
	readonly detail: string;
	/** Structured rooms bodies (solver/business 409/422): the code key. */
	readonly code: string | null;
	/** Structured rooms bodies: the offending participant, when present. */
	readonly participantId: string | null;
	/** 402 only: the plan the client must upgrade to. */
	readonly requiredPlan: PlanCode | null;
	/** 429 only (AI endpoints): seconds until the UTC-midnight reset. */
	readonly retryAfterSeconds: number | null;
	/** FastAPI 422 request-validation issues. */
	readonly validation: ReadonlyArray<ValidationIssue> | null;

	constructor(status: number, body: ErrorBody) {
		const raw = body.detail;
		let detail: string;
		let code: string | null = null;
		let participantId: string | null = null;
		let validation: ReadonlyArray<ValidationIssue> | null = null;

		if (typeof raw === 'string') {
			detail = raw;
		} else if (Array.isArray(raw)) {
			detail = 'validation_error';
			validation = raw;
		} else if (raw && typeof raw === 'object' && 'code' in raw && typeof raw.code === 'string') {
			// rooms.py structured failures (DrawError codes, too_few_participants).
			code = raw.code;
			detail = code;
			if ('participant_id' in raw && raw.participant_id !== null && raw.participant_id !== undefined) {
				participantId = String(raw.participant_id);
			}
		} else if (raw && typeof raw === 'object' && 'status' in raw) {
			// health.py 503: {"status":"degraded","db":bool,"redis":bool}.
			detail = String((raw as { status?: unknown }).status ?? 'degraded');
		} else {
			detail = 'unexpected_error';
		}

		const extras: string[] = [];
		if (body.required_plan !== undefined) extras.push(`required_plan=${body.required_plan}`);
		if (body.retry_after_seconds !== undefined) extras.push(`retry_after_seconds=${body.retry_after_seconds}`);

		super(`Wenyro API ${status} ${detail}${extras.length > 0 ? ` (${extras.join(', ')})` : ''}`);
		this.name = 'ApiError';
		this.status = status;
		this.body = body;
		this.detail = detail;
		this.code = code;
		this.participantId = participantId;
		this.requiredPlan = body.required_plan ?? null;
		this.retryAfterSeconds = body.retry_after_seconds ?? null;
		this.validation = validation;
	}
}

async function toApiError(response: Response): Promise<ApiError> {
	let body: ErrorBody;
	try {
		body = (await response.json()) as ErrorBody;
	} catch {
		// Non-JSON failure (proxy error page, empty body): still a typed error.
		body = { detail: `http_${response.status}` };
	}
	return new ApiError(response.status, body);
}

// ---------------------------------------------------------------------------
// Request plumbing
// ---------------------------------------------------------------------------

interface RequestOptions {
	method?: string;
	/** JSON body — sets content-type and serializes. `undefined` fields are dropped, which matches the backend's exclude_unset semantics. */
	json?: unknown;
	/** Raw body (FormData for the image upload). */
	body?: BodyInit;
	signal?: AbortSignal;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
	const headers = new Headers();
	if (options.json !== undefined) headers.set('content-type', 'application/json');
	if (token !== null) headers.set('authorization', `Bearer ${token}`);
	const response = await fetch(`${API_PREFIX}${path}`, {
		method: options.method ?? 'GET',
		headers,
		body: options.json !== undefined ? JSON.stringify(options.json) : options.body,
		signal: options.signal
	});
	if (!response.ok) throw await toApiError(response);
	// Every Wenyro endpoint answers with a JSON body (even DELETEs).
	return (await response.json()) as T;
}

// ---------------------------------------------------------------------------
// Shared domain types (backend literals)
// ---------------------------------------------------------------------------

export type DrawMode = 'honest' | 'cupid' | 'director';
export type RoomStatus = 'lobby' | 'drawn';
export type GiftStatus = 'pending' | 'bought' | 'gifted';
export type ConstraintType = 'force' | 'exclude';

// --- health -----------------------------------------------------------------

export interface HealthResponse {
	status: 'ok';
	db: boolean;
	redis: boolean;
}

// --- auth --------------------------------------------------------------------

export interface TokenResponse {
	token: string;
}

export interface LinkTokenResponse {
	link_token: string;
	/** LINK_TOKEN_TTL_SECONDS = 900 (app/core/security.py). */
	expires_in: number;
}

/** GET/PATCH /auth/me — the exact key set of auth.py `_user_payload`. */
export interface User {
	id: string;
	display_name: string;
	avatar_url: string;
	email: string | null;
	birthday: string | null;
	telegram_id: number | null;
	telegram_username: string;
	created_at: string;
}

/**
 * PATCH /auth/me. `display_name`/`avatar_url` reject explicit JSON null on
 * the backend (422) — the type omits null so callers cannot build that body.
 */
export interface UserPatch {
	display_name?: string;
	avatar_url?: string;
	birthday?: string | null;
	email?: string | null;
}

// --- rooms -------------------------------------------------------------------

/** POST /rooms body (RoomCreate schema, schemas/room.py). */
export interface RoomCreateRequest {
	title: string;
	description?: string;
	budget_min?: number;
	budget_max?: number;
	draw_mode?: DrawMode;
	no_mutual_pairs?: boolean;
	theme_preset?: string;
	plan_code?: PlanCode;
}

/** Anonymous tier of GET /rooms/{code}. */
export interface RoomCard {
	code: string;
	title: string;
	description: string | null;
	status: RoomStatus;
	plan_code: PlanCode;
	budget_min: number | null;
	budget_max: number | null;
	currency: string;
	theme_preset: string;
	participants_count: number;
}

/** GET /rooms/{code} — extended keys appear only for participants. */
export interface RoomDetail extends RoomCard {
	draw_mode?: DrawMode;
	my_participant_id?: string;
	participants?: ParticipantCard[];
	/** Present when status === "drawn" (rooms.py): a role hint, never the receiver. */
	my_assignment_hint?: { role: 'santa' };
}

/** rooms.py `_participant_card` — five keys, zero-leak by construction. */
export interface ParticipantCard {
	participant_id: string;
	display_name: string;
	avatar_url: string;
	wishlist_filled: boolean;
	gift_status: GiftStatus;
}

/** POST /rooms (201). */
export interface CreateRoomResponse extends RoomCard {
	draw_mode: DrawMode;
	my_participant_id: string;
}

/** POST /rooms/{code}/join (201). */
export interface JoinRoomResponse {
	participant_id: string;
	gift_status: GiftStatus;
	participants_count: number;
}

/** ConstraintCreate body (schemas/room.py) — DELETE takes the same shape. */
export interface ConstraintCreateRequest {
	constraint_type: ConstraintType;
	giver_participant_id: string;
	receiver_participant_id: string;
}

/** POST /rooms/{code}/constraints (201). */
export interface ConstraintResponse {
	constraint_id: string;
	constraint_type: ConstraintType;
	giver_participant_id: string;
	receiver_participant_id: string;
}

/**
 * GET /rooms/{code}/constraints (Stage 16A) — organizer-only read of every
 * saved rule (lobby AND drawn rooms). Non-organizers get 403 not_organizer,
 * unknown rooms 404 room_not_found. Note the row key is `id` — unlike the
 * POST response (`constraint_id`).
 */
export interface ConstraintsListResponse {
	constraints: Array<{
		id: string;
		giver_participant_id: string;
		receiver_participant_id: string;
		constraint_type: ConstraintType;
	}>;
}

export interface DeletedResponse {
	deleted: boolean;
}

/** POST /rooms/{code}/validate-draw (dry-run). */
export interface ValidateDrawResponse {
	valid: boolean;
}

/** POST /rooms/{code}/draw. */
export interface DrawResponse {
	status: 'drawn';
	pairs: number;
}

/** GET /rooms/{code}/my-assignment — the santa's card, receiver only. */
export interface MyAssignment {
	role: 'santa';
	receiver: {
		participant_id: string;
		display_name: string;
		avatar_url: string;
		wishlist: Array<{
			title: string | null;
			url: string | null;
			price_rub: number | null;
			comment: string | null;
		}>;
	};
}

/** GET /rooms/{code}/director-matrix. */
export interface DirectorMatrix {
	pairs: Array<{
		giver: MatrixSide;
		receiver: MatrixSide;
		gift_status: GiftStatus;
	}>;
	progress: {
		bought: number;
		gifted: number;
		total: number;
	};
}

export interface MatrixSide {
	participant_id: string;
	display_name: string;
	avatar_url: string;
}

// --- wishlist ------------------------------------------------------------------

/** wishlist.py `_item_card`. */
export interface WishlistItem {
	item_id: string;
	room_id: string | null;
	title: string;
	url: string | null;
	price_rub: number | null;
	image_url: string | null;
	comment: string | null;
	sort_order: number;
	created_at: string;
}

export interface WishlistListResponse {
	items: WishlistItem[];
}

/**
 * POST /wishlist (WishlistItemCreate). title-or-url is required server-side
 * (422 title_or_url_required). Nulls for url/image_url/price_rub/comment
 * are accepted; title must never be null.
 */
export interface WishlistItemCreateRequest {
	title?: string;
	url?: string;
	price_rub?: number;
	image_url?: string;
	comment?: string;
	room_code?: string;
	sort_order?: number;
}

/**
 * PATCH /wishlist/{item_id}. `title`/`sort_order` are NOT NULL columns and
 * the backend rejects explicit null with 422 — the type omits null for them.
 */
export interface WishlistItemPatchRequest {
	title?: string;
	url?: string | null;
	price_rub?: number | null;
	image_url?: string | null;
	comment?: string | null;
	sort_order?: number;
}

/**
 * POST /wishlist/parse-url — a SOFT 200 even on failure (og_parser never
 * 500s). Success: {"parsed": true, title?, image_url?, description?,
 * price_rub?}; failure: {"parsed": false, reason}.
 */
export interface ParseUrlResponse {
	parsed: boolean;
	reason?: string;
	title?: string | null;
	image_url?: string | null;
	description?: string | null;
	price_rub?: number | null;
}

/** POST /wishlist/upload-image — the local /uploads/<uuid>.webp (or S3) path. */
export interface UploadImageResponse {
	url: string;
}

// --- chat ------------------------------------------------------------------------

/** The masked santa (chat.py MASKED_SANTA) — shown to the giftee, never a real card. */
export interface MaskedSanta {
	role: 'santa';
	label: string;
	avatar: string;
}

/** A real participant card (chat.py, same shape as rooms.py). */
export interface ChatCounterpartCard {
	participant_id: string;
	display_name: string;
	avatar_url: string;
}

export type ChatCounterpart = ChatCounterpartCard | MaskedSanta;

/** GET /rooms/{code}/chats — [] while the room is in the lobby. */
export interface ChatThreadCard {
	thread_id: string;
	room_code: string;
	role: 'as_santa' | 'as_giftee';
	counterpart: ChatCounterpart;
	unread_count: number;
}

/**
 * chat.py `_serialize_message`: `sender` is "me" for the viewer's own
 * messages, the MASKED santa object when a giftee reads a santa message,
 * and the counterpart's real card otherwise.
 */
export interface ChatMessageView {
	message_id: string;
	sender: 'me' | MaskedSanta | ChatCounterpartCard;
	body: string;
	image_url: string | null;
	read_at: string | null;
	created_at: string;
}

/** POST /chats/{thread_id}/read — rows flipped by the idempotent UPDATE. */
export interface MarkReadResponse {
	updated: number;
}

// --- websocket ------------------------------------------------------------------

/** Server frames on /ws/chat/{thread_id}. "ready" arrives first. */
export type ChatSocketEvent =
	| { type: 'ready' }
	| (ChatMessageView & { type: 'new_message' })
	| { type: 'typing'; role: 'santa' | 'giftee' }
	| { type: 'messages_read'; reader_role: 'santa' | 'giftee'; at: string };

export interface ChatSocketHandlers {
	onEvent(event: ChatSocketEvent): void;
	onClose(code: number, reason: string): void;
	onError?(error: Error): void;
}

export interface ChatSocket {
	/** {"type":"message", body?, image_url?} — image_url must be a /uploads/ path. */
	send(body: string, imageUrl?: string | null): void;
	/** {"type":"typing"}. */
	typing(): void;
	close(): void;
}

function parseWsEvent(data: unknown): ChatSocketEvent | null {
	if (typeof data !== 'object' || data === null) return null;
	const type = (data as { type?: unknown }).type;
	if (type === 'ready') return { type: 'ready' };
	if (type === 'new_message' || type === 'typing' || type === 'messages_read') {
		return data as ChatSocketEvent;
	}
	return null;
}

/**
 * WS /ws/chat/{thread_id} — mounted on the app ROOT (app/main.py), NOT under
 * /api/v1. Auth via the in-memory JWT (`access_token` query param) with the
 * HttpOnly cookie as fallback. Close codes: 4401 unauthenticated, 4403 not a
 * thread member (unknown threads included), 4400 invalid frame.
 */
export function connectChat(threadId: string, handlers: ChatSocketHandlers): ChatSocket | null {
	if (typeof window === 'undefined') return null;
	const url = new URL(`/ws/chat/${threadId}`, window.location.origin);
	url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
	if (token !== null) url.searchParams.set('access_token', token);

	const socket = new WebSocket(url);
	socket.onmessage = (event: MessageEvent) => {
		try {
			const parsed = parseWsEvent(JSON.parse(String(event.data)));
			if (parsed !== null) handlers.onEvent(parsed);
		} catch {
			// The server only ever sends valid JSON frames; ignore the rest.
		}
	};
	socket.onclose = (event: CloseEvent) => handlers.onClose(event.code, event.reason);
	socket.onerror = () => handlers.onError?.(new Error(`chat socket error (thread ${threadId})`));

	return {
		send(body, imageUrl = null): void {
			// Backend rejects image_url that is not a /uploads/ path (close 4400).
			if (imageUrl !== null && !imageUrl.startsWith('/uploads/')) {
				throw new Error('image_url must be a /uploads/ path');
			}
			if (!body && !imageUrl) {
				throw new Error('message needs a body or an image');
			}
			if (body.length > 2000) {
				throw new Error('body exceeds 2000 characters');
			}
			socket.send(JSON.stringify({ type: 'message', body, image_url: imageUrl }));
		},
		typing(): void {
			socket.send(JSON.stringify({ type: 'typing' }));
		},
		close(): void {
			socket.close();
		}
	};
}

// --- ai ------------------------------------------------------------------------

/** SuggestInput (app/services/ai_concierge.py). */
export interface AiSuggestRequest {
	recipient_profile: string;
	interests?: string[];
	budget_min: number;
	budget_max: number;
}

/**
 * One validated idea. `ozon_url`/`wb_url` are built SERVER-side from
 * `search_query` (ai_concierge._finalize) — model-suggested links are
 * ignored, so these two keys are always present on every idea.
 */
export interface AiIdea {
	title: string;
	why_fits: string;
	estimated_price_rub: number;
	search_query: string;
	ozon_url: string;
	wb_url: string;
}

/** Both AI endpoints answer in the envelope {"ideas": [...]} (exactly 5). */
export interface AiSuggestResponse {
	ideas: AiIdea[];
}

// --- push -------------------------------------------------------------------------

/** GET /push/vapid-key — "" means push is not configured (documented contract). */
export interface VapidKeyResponse {
	public_key: string;
}

/** POST /push/subscribe body (push.py SubscribeRequest). */
export interface PushSubscribeRequest {
	endpoint: string;
	keys: {
		p256dh: string;
		auth: string;
	};
}

export interface PushStatusResponse {
	status: 'subscribed' | 'unsubscribed';
}

// --- billing ------------------------------------------------------------------------

/** CreateOrderRequest (schemas/billing.py). */
export interface CreateOrderRequest {
	room_code: string;
	plan_code: PlanCode;
	promo_code?: string;
}

/**
 * POST /billing/create-order. A 100% promo pays instantly: payment_url is
 * null and status is "paid" without any provider round-trip. Stage 17: when
 * the provider cannot produce the payment form (cashera without a key or
 * unreachable), the pending order still EXISTS — the response carries
 * `provider_state: "not_configured" | "unavailable"` and order details for
 * the checkout status screen (the form appears after key activation).
 */
export interface CreateOrderResponse {
	order_id: string;
	payment_url: string | null;
	status: 'pending' | 'paid';
	/** Present (with payment_url === null) only when no payment form exists yet. */
	provider_state?: 'not_configured' | 'unavailable';
	amount_rub?: number;
	plan_code?: PlanCode;
	room_code?: string;
	email?: string;
}

/** POST /billing/promo-preview — soft-200 preview, nothing is consumed. */
export interface PromoPreviewResponse {
	valid: boolean;
	/** Set only when valid is false (Stage 17: always "promo_invalid"). */
	reason?: 'promo_invalid';
	amount_rub?: number;
}

/** GET /rooms/mine — rooms the caller organizes, newest first. */
export interface MyRoom {
	code: string;
	title: string;
	plan_code: PlanCode;
	max_participants: number;
	created_at: string;
}

// ---------------------------------------------------------------------------
// Endpoint surface
// ---------------------------------------------------------------------------

function roomPath(code: string, suffix = ''): string {
	// Room codes are 8 chars from CODE_ALPHABET; encode anyway — never a guess.
	return `/rooms/${encodeURIComponent(code)}${suffix}`;
}

export const api = {
	health: (): Promise<HealthResponse> => request('/health'),

	auth: {
		/**
		 * POST /auth/telegram — Mini App auto-login. 401 `invalid_init_data`.
		 * The JWT also arrives here in the body (the cookie alone is not
		 * readable for the Bearer flow).
		 */
		telegram(initData: string): Promise<TokenResponse> {
			return request('/auth/telegram', { method: 'POST', json: { init_data: initData } });
		},
		/** POST /auth/web-guest — 422 when display_name is empty. */
		webGuest(displayName: string, email?: string): Promise<TokenResponse> {
			return request('/auth/web-guest', {
				method: 'POST',
				json: { display_name: displayName, email }
			});
		},
		/** POST /auth/link-token — short-lived bridge for web users (900s). */
		linkToken(): Promise<LinkTokenResponse> {
			return request('/auth/link-token', { method: 'POST' });
		},
		/**
		 * POST /auth/recovery-link — one-shot 90-day URL that restores this
		 * session on any device. 403 not_participant / 404 room_not_found.
		 */
		recoveryLink(roomCode: string): Promise<{ url: string; expires_in: number }> {
			return request('/auth/recovery-link', { method: 'POST', json: { room_code: roomCode } });
		},
		/**
		 * GET /auth/recovery/redeem?rk=... — consumes the token and re-establishes
		 * the HttpOnly session (the Bearer flow gets the body token). 404
		 * invalid_recovery_token for unknown/expired/already-used tokens.
		 */
		redeemRecovery(rk: string): Promise<TokenResponse> {
			return request(`/auth/recovery/redeem?rk=${encodeURIComponent(rk)}`);
		},
		me(): Promise<User> {
			return request('/auth/me');
		},
		patchMe(patch: UserPatch): Promise<User> {
			return request('/auth/me', { method: 'PATCH', json: patch });
		}
	},

	rooms: {
		/** POST /rooms — 201; 402 plan_upgrade_required for paid plan_code values. */
		create(body: RoomCreateRequest): Promise<CreateRoomResponse> {
			return request('/rooms', { method: 'POST', json: body });
		},
		/** GET /rooms/{code} — public card, extended for participants. 404 room_not_found. */
		get(code: string): Promise<RoomDetail> {
			return request(roomPath(code));
		},
		/** POST /rooms/{code}/join — 409 already_joined / room_not_in_lobby; 402 plan_limit_reached. */
		join(code: string): Promise<JoinRoomResponse> {
			return request(roomPath(code, '/join'), { method: 'POST' });
		},
		/**
		 * POST /rooms/{code}/constraints — 201. 402 plan_upgrade_required
		 * (force on free, 2nd exclude on free); 409 constraint_already_exists
		 * / room_not_in_lobby; 422 structured solver codes.
		 */
		addConstraint(code: string, body: ConstraintCreateRequest): Promise<ConstraintResponse> {
			return request(roomPath(code, '/constraints'), { method: 'POST', json: body });
		},
		/** DELETE /rooms/{code}/constraints — takes a ConstraintCreate-shaped body. */
		deleteConstraint(code: string, body: ConstraintCreateRequest): Promise<DeletedResponse> {
			return request(roomPath(code, '/constraints'), { method: 'DELETE', json: body });
		},
		/** GET /rooms/{code}/constraints — 403 not_organizer; 404 room_not_found. */
		listConstraints(code: string): Promise<ConstraintsListResponse> {
			return request(roomPath(code, '/constraints'));
		},
		/** POST /rooms/{code}/validate-draw — {"valid": true} or 422 solver codes. */
		validateDraw(code: string): Promise<ValidateDrawResponse> {
			return request(roomPath(code, '/validate-draw'), { method: 'POST' });
		},
		/**
		 * POST /rooms/{code}/draw — 409 room_not_in_lobby (string) OR
		 * {"code":"too_few_participants",...} (object) — ApiError.code carries it.
		 */
		draw(code: string): Promise<DrawResponse> {
			return request(roomPath(code, '/draw'), { method: 'POST' });
		},
		/** GET /rooms/{code}/my-assignment — 404 not_a_participant; 409 room_not_drawn / assignment_not_ready. */
		myAssignment(code: string): Promise<MyAssignment> {
			return request(roomPath(code, '/my-assignment'));
		},
		/** PATCH /rooms/{code}/my-status. */
		patchMyStatus(code: string, giftStatus: GiftStatus): Promise<{ gift_status: GiftStatus }> {
			return request(roomPath(code, '/my-status'), {
				method: 'PATCH',
				json: { gift_status: giftStatus }
			});
		},
		/** GET /rooms/{code}/director-matrix — 403 honest_mode / matrix_is_director_only. */
		directorMatrix(code: string): Promise<DirectorMatrix> {
			return request(roomPath(code, '/director-matrix'));
		},
		/** GET /rooms/mine — rooms the caller ORGANIZES, newest first (401 anon). */
		mine(): Promise<{ rooms: MyRoom[] }> {
			return request('/rooms/mine');
		}
	},

	wishlist: {
		/**
		 * GET /wishlist — without roomCode: the user's global items
		 * (room_id null); with roomCode (Stage 16A): the caller's own items
		 * scoped to that room, same serializer/ordering. Unknown code /
		 * non-participant → 404 room_not_found / not_a_participant.
		 */
		list(roomCode?: string): Promise<WishlistListResponse> {
			const query = roomCode !== undefined ? `?room_code=${encodeURIComponent(roomCode)}` : '';
			return request(`/wishlist${query}`);
		},
		/** POST /wishlist — 422 title_or_url_required when both are missing. */
		create(body: WishlistItemCreateRequest): Promise<WishlistItem> {
			return request('/wishlist', { method: 'POST', json: body });
		},
		patch(itemId: string, body: WishlistItemPatchRequest): Promise<WishlistItem> {
			return request(`/wishlist/${encodeURIComponent(itemId)}`, { method: 'PATCH', json: body });
		},
		/** 404 item_not_found (foreign and missing items are indistinguishable). */
		delete(itemId: string): Promise<DeletedResponse> {
			return request(`/wishlist/${encodeURIComponent(itemId)}`, { method: 'DELETE' });
		},
		/** POST /wishlist/parse-url — soft failures return parsed:false + reason. */
		parseUrl(url: string): Promise<ParseUrlResponse> {
			return request('/wishlist/parse-url', { method: 'POST', json: { url } });
		},
		/** POST /wishlist/upload-image — 413 file_too_large (>5 MiB), 415 invalid_image. */
		uploadImage(file: File): Promise<UploadImageResponse> {
			const form = new FormData();
			form.append('file', file);
			return request('/wishlist/upload-image', { method: 'POST', body: form });
		}
	},

	chat: {
		/** GET /rooms/{code}/chats — [] before the draw; 404 not_a_participant. */
		threads(roomCode: string): Promise<ChatThreadCard[]> {
			return request(roomPath(roomCode, '/chats'));
		},
		/** GET /chats/{thread_id}/messages — 404 thread_not_found, 403 not_a_thread_member. */
		messages(threadId: string): Promise<ChatMessageView[]> {
			return request(`/chats/${encodeURIComponent(threadId)}/messages`);
		},
		/** POST /chats/{thread_id}/read — idempotent; {"updated": n}. */
		markRead(threadId: string): Promise<MarkReadResponse> {
			return request(`/chats/${encodeURIComponent(threadId)}/read`, { method: 'POST' });
		}
	},

	ai: {
		/** POST /ai/suggest — public, 3/day per IP. 429 rate_limited + retry_after_seconds. */
		suggest(body: AiSuggestRequest): Promise<AiSuggestResponse> {
			return request('/ai/suggest', { method: 'POST', json: body });
		},
		/** POST /rooms/{code}/ai-suggest — room-scoped, 3/day (free) or 30/day (paid). */
		roomSuggest(roomCode: string, body: AiSuggestRequest): Promise<AiSuggestResponse> {
			return request(roomPath(roomCode, '/ai-suggest'), { method: 'POST', json: body });
		}
	},

	push: {
		/** GET /push/vapid-key — public; "" means push is disabled server-side. */
		vapidKey(): Promise<VapidKeyResponse> {
			return request('/push/vapid-key');
		},
		subscribe(body: PushSubscribeRequest): Promise<PushStatusResponse> {
			return request('/push/subscribe', { method: 'POST', json: body });
		},
		/** DELETE /push/subscribe — 404 subscription_not_found. */
		unsubscribe(endpoint: string): Promise<PushStatusResponse> {
			return request('/push/subscribe', { method: 'DELETE', json: { endpoint } });
		}
	},

	billing: {
		/**
		 * POST /billing/create-order — organizer only (403 not_organizer);
		 * 409 pending_order_exists / already_have_plan; 422 unknown_plan_code /
		 * free_plan / promo_invalid / downgrade_not_supported. Stage 17: a
		 * not-configured/unavailable provider is NO LONGER a 503 — the pending
		 * order is kept and `provider_state` tells the client which screen to
		 * show.
		 */
		createOrder(body: CreateOrderRequest): Promise<CreateOrderResponse> {
			return request('/billing/create-order', { method: 'POST', json: body });
		},
		/**
		 * POST /billing/promo-preview — public (anonymous allowed; a room_code
		 * requires the organizer: anonymous 401, foreign 403, unknown 404).
		 * Invalid promo is a SOFT 200 {"valid": false, "reason"}.
		 */
		promoPreview(body: {
			plan_code: PlanCode;
			promo_code?: string;
			room_code?: string;
		}): Promise<PromoPreviewResponse> {
			return request('/billing/promo-preview', { method: 'POST', json: body });
		},
		/**
		 * POST /billing/orders/{id}/cancel — release the caller's own pending
		 * order (the checkout 409 «Отменить и продолжить» path). 403
		 * not_order_owner, 404 order_not_found, 409 order_not_pending.
		 */
		cancelOrder(orderId: string): Promise<{ status: 'cancelled' }> {
			return request(`/billing/orders/${encodeURIComponent(orderId)}/cancel`, {
				method: 'POST'
			});
		}
	}
};
