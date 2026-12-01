<script lang="ts">
	/**
	 * ChatDrawer — the anonymous chat surface for a drawn room (Stage 15).
	 *
	 * Backend contract (chat.py + app/main.py, mirrored in api.ts Stage 12):
	 * - GET /rooms/{code}/chats — exactly two thread cards for every
	 *   participant of a drawn room: `as_santa` («Мой Подопечный», the real
	 *   counterpart card — a giftee is never secret from their santa) and
	 *   `as_giftee` («Мой Санта», the MASKED santa object {role,label,
	 *   avatar}). Both are rendered AS RETURNED — zero-leak rule: nothing
	 *   about the real santa is ever displayed on the giftee side because
	 *   the API never sends it.
	 * - GET /chats/{thread_id}/messages + POST /chats/{thread_id}/read —
	 *   history and read receipts. EVERY thread open/switch refetches the
	 *   history (review I-1: an outage-window message must not stay
	 *   invisible behind a cached list) and reconciles the thread's unread
	 *   badge from the fresh list; the read POST fires only when the fresh
	 *   view actually shows the unread messages — never against a stale or
	 *   failed view. A live incoming message is read immediately when its
	 *   thread is the open one, otherwise it bumps the unread badge and
	 *   shows one gentle toast.
	 * - WS /ws/chat/{thread_id}?access_token= — `ready` after accept;
	 *   events new_message (per-recipient views: `sender` is "me" for own
	 *   messages, the masked object for a giftee viewing santa messages),
	 *   typing {role}, messages_read {reader_role, at}. Own messages show
	 *   ✓ (sent) / ✓✓ (read_at set by the peer's read).
	 * - Reconnect policy (owner rule): exponential backoff 1s→2s→4s→8s,
	 *   capped at 15s; reset to 1s on a successful `ready`; NO reconnect
	 *   on close 4401/4403/4400 — 4401 means the auth session is gone
	 *   (the drawer says «обновите страницу»), 4403/4400 are terminal for
	 *   the socket. Returning to the tab (visibilitychange) reconnects
	 *   immediately. No heartbeat: the server has none either.
	 * - Images: uploaded via POST /wishlist/upload-image (the only upload
	 *   endpoint, returns a /uploads/ path ≤512 chars — the length guard
	 *   is server-side 4400), then sent as image_url. Send is disabled
	 *   while body AND image are both empty.
	 *
	 * The drawer works from REST alone: the WS is an enhancement, so a dead
	 * socket (mocked/offline environment) leaves a fully rendered history.
	 */

	import {
		api,
		ApiError,
		connectChat,
		type ChatCounterpart,
		type ChatMessageView,
		type ChatSocket,
		type ChatSocketEvent,
		type ChatThreadCard,
		type MaskedSanta
	} from '$lib/api';
	import { focusFirstIn, handleTabTrap } from '$lib/focus';
	import { hapticImpact, hapticNotification, hapticSelect } from '$lib/telegram';
	import {
		Check,
		CheckCheck,
		Gift,
		ImagePlus,
		LoaderCircle,
		MessageCircle,
		SendHorizontal,
		X
	} from 'lucide-svelte';

	type Props = { roomCode: string };
	let { roomCode }: Props = $props();

	type ThreadsState = 'loading' | 'ready' | 'error';
	type SocketStatus = 'connecting' | 'open' | 'retrying' | 'fatal';

	const ROLE_LABELS: Record<ChatThreadCard['role'], string> = {
		as_santa: 'Мой Подопечный',
		as_giftee: 'Мой Санта'
	};
	const ROLE_HINTS: Record<ChatThreadCard['role'], string> = {
		as_santa: 'вы дарите подарок этому человеку',
		as_giftee: 'этот человек дарит подарок вам'
	};
	/** Brief-mandated backoff ladder, capped at 15s. */
	const BACKOFF_STEPS = [1000, 2000, 4000, 8000, 15000];
	const TYPING_THROTTLE_MS = 1200;
	const TYPING_SHOW_MS = 2600;
	const NOTIFY_SHOW_MS = 2600;

	// --- thread list ----------------------------------------------------------
	let threads = $state<ChatThreadCard[]>([]);
	let threadsState = $state<ThreadsState>('loading');

	// --- drawer ---------------------------------------------------------------
	let open = $state(false);
	let activeThreadId = $state<string | null>(null);
	let messagesByThread = $state<Record<string, ChatMessageView[]>>({});
	/** 'loading' | 'ready' | 'error' per thread. */
	let historyState = $state<Record<string, ThreadsState>>({});
	/** Per-thread socket status for hints + the send guard. */
	let socketStatus = $state<Record<string, SocketStatus>>({});
	/** Consecutive reconnect failures per thread (drives the retry hint). */
	let failCount = $state<Record<string, number>>({});
	let peerTyping = $state<Record<string, boolean>>({});
	let avatarBroken = $state<Record<string, boolean>>({});
	/** Full-size image overlay (an /uploads/ path from a message). */
	let lightbox = $state<string | null>(null);

	// --- composer --------------------------------------------------------------
	let draft = $state('');
	let stagedImage = $state<string | null>(null);
	let uploading = $state(false);
	let uploadError = $state<string | null>(null);
	let composerError = $state<string | null>(null);

	// --- background notification -----------------------------------------------
	let notification = $state<string | null>(null);

	// --- non-reactive runtime (sockets, timers) ---------------------------------
	interface ThreadRuntime {
		socket: ChatSocket | null;
		timer: ReturnType<typeof setTimeout> | null;
		typingTimer: ReturnType<typeof setTimeout> | null;
		/** Index into BACKOFF_STEPS for the next retry; 0 after a ready. */
		backoffIndex: number;
		/** Set by unmount: no further retries or timers may fire. */
		stopped: boolean;
	}
	const runtimes = new Map<string, ThreadRuntime>();
	let notifyTimer: ReturnType<typeof setTimeout> | null = null;
	let lastTypingSent = 0;
	let dialogEl = $state<HTMLElement | null>(null);
	let messagesEl = $state<HTMLElement | null>(null);

	const activeThread = $derived(
		threads.find((t) => t.thread_id === activeThreadId) ?? null
	);
	const canSend = $derived(
		activeThreadId !== null &&
			socketStatus[activeThreadId] === 'open' &&
			(draft.trim().length > 0 || stagedImage !== null)
	);
	const activeMessages = $derived(activeThreadId !== null ? (messagesByThread[activeThreadId] ?? []) : []);
	const activeHistory = $derived(activeThreadId !== null ? historyState[activeThreadId] : undefined);
	const activeHint = $derived(activeThreadId !== null ? socketHint(activeThreadId) : null);

	function myRole(threadId: string): 'santa' | 'giftee' {
		return threads.find((t) => t.thread_id === threadId)?.role === 'as_santa' ? 'santa' : 'giftee';
	}

	function isMasked(counterpart: ChatCounterpart): counterpart is MaskedSanta {
		return typeof counterpart === 'object' && counterpart !== null && 'label' in counterpart;
	}

	function counterpartLabel(thread: ChatThreadCard): string {
		return isMasked(thread.counterpart) ? thread.counterpart.label : thread.counterpart.display_name;
	}

	function counterpartAvatar(thread: ChatThreadCard): string {
		return isMasked(thread.counterpart) ? thread.counterpart.avatar : thread.counterpart.avatar_url;
	}

	function timeOf(iso: string): string {
		const date = new Date(iso);
		return Number.isNaN(date.getTime())
			? ''
			: date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
	}

	function socketHint(threadId: string): string | null {
		const status = socketStatus[threadId];
		if (status === undefined || status === 'open' || status === 'connecting') return null;
		if (status === 'retrying') {
			// Silent for the first quick failures (owner rule: WS errors
			// retry quietly); the hint appears only when the outage persists.
			return (failCount[threadId] ?? 0) >= 2
				? 'Чат переподключается — история доступна, новые сообщения придут сразу после связи.'
				: null;
		}
		return 'Сессия чата закрыта — обновите страницу, чтобы продолжить переписку.';
	}

	function uploadErrorMessage(err: unknown): string {
		if (err instanceof ApiError && err.status === 413) {
			return 'Файл больше 5 МБ — выберите фото поменьше или сожмите его.';
		}
		if (err instanceof ApiError && err.status === 415) {
			return 'Это не изображение или неподдерживаемый формат (нужен JPG, PNG или WebP).';
		}
		return 'Не удалось загрузить фото — попробуйте ещё раз.';
	}

	// --- thread list load ---------------------------------------------------------

	async function loadThreads(): Promise<void> {
		threadsState = 'loading';
		try {
			const list = await api.chat.threads(roomCode);
			threads = list;
			threadsState = 'ready';
			for (const thread of list) {
				void connectThread(thread.thread_id);
			}
		} catch {
			threadsState = 'error';
		}
	}

	$effect(() => {
		void loadThreads();
		return () => stopAll();
	});

	// --- sockets (imperative, non-reactive) ------------------------------------------

	function runtime(threadId: string): ThreadRuntime {
		let rt = runtimes.get(threadId);
		if (rt === undefined) {
			rt = { socket: null, timer: null, typingTimer: null, backoffIndex: 0, stopped: false };
			runtimes.set(threadId, rt);
		}
		return rt;
	}

	function connectThread(threadId: string): void {
		const rt = runtime(threadId);
		if (rt.stopped || rt.socket !== null) return;
		socketStatus[threadId] = 'connecting';
		const socket = connectChat(threadId, {
			onEvent: (event) => handleEvent(threadId, event),
			onClose: (code) => handleClose(threadId, code)
		});
		if (socket === null) {
			// Non-browser context (SSR guard in api.ts) — nothing to do.
			return;
		}
		rt.socket = socket;
	}

	function handleClose(threadId: string, code: number): void {
		const rt = runtime(threadId);
		rt.socket = null;
		if (rt.stopped) return;
		if (code === 4401 || code === 4403 || code === 4400) {
			// Owner rule: these closes are terminal — no infinite reconnect.
			socketStatus[threadId] = 'fatal';
			return;
		}
		socketStatus[threadId] = 'retrying';
		failCount[threadId] = (failCount[threadId] ?? 0) + 1;
		const delay = BACKOFF_STEPS[Math.min(rt.backoffIndex, BACKOFF_STEPS.length - 1)];
		rt.backoffIndex = Math.min(rt.backoffIndex + 1, BACKOFF_STEPS.length - 1);
		rt.timer = setTimeout(() => {
			rt.timer = null;
			connectThread(threadId);
		}, delay);
	}

	function handleEvent(threadId: string, event: ChatSocketEvent): void {
		if (event.type === 'ready') {
			const rt = runtime(threadId);
			rt.backoffIndex = 0; // successful subscribe resets the ladder
			failCount[threadId] = 0;
			socketStatus[threadId] = 'open';
			void syncAfterReady(threadId);
			return;
		}
		if (event.type === 'new_message') {
			appendMessage(threadId, event);
			if (event.sender !== 'me') {
				if (open && activeThreadId === threadId) {
					void markRead(threadId);
				} else {
					const thread = threads.find((t) => t.thread_id === threadId);
					if (thread !== undefined) {
						threads = threads.map((t) =>
							t.thread_id === threadId ? { ...t, unread_count: t.unread_count + 1 } : t
						);
						notify(`Новое сообщение: ${counterpartLabel(thread)}`);
					}
				}
			}
			return;
		}
		if (event.type === 'typing') {
			// Only the PEER's typing is displayed; my own echo is ignored.
			if (event.role !== myRole(threadId)) showTyping(threadId);
			return;
		}
		// messages_read: reader_role is the role that just read. When the
		// peer read my messages, every own message in the thread gains
		// read_at (✓ → ✓✓).
		if (event.type === 'messages_read' && event.reader_role !== myRole(threadId)) {
			const list = messagesByThread[threadId] ?? [];
			messagesByThread[threadId] = list.map((m) =>
				m.sender === 'me' && m.read_at === null ? { ...m, read_at: event.at } : m
			);
		}
	}

	function showTyping(threadId: string): void {
		peerTyping[threadId] = true;
		const rt = runtime(threadId);
		if (rt.typingTimer !== null) clearTimeout(rt.typingTimer);
		rt.typingTimer = setTimeout(() => {
			rt.typingTimer = null;
			peerTyping[threadId] = false;
		}, TYPING_SHOW_MS);
	}

	function appendMessage(threadId: string, message: ChatMessageView): void {
		const list = messagesByThread[threadId];
		if (list !== undefined) {
			if (list.some((m) => m.message_id === message.message_id)) return;
			messagesByThread[threadId] = [...list, message];
		} else {
			// No local list (the thread was never opened, or its history load
			// failed): the live event still deserves display — seed the list
			// (review minor 5: the own echo must not vanish after a failed
			// history load) and lift error/loading so the messages render
			// instead of the state card.
			messagesByThread[threadId] = [message];
			historyState[threadId] = 'ready';
		}
	}

	/** After a (re)connect the client may have missed events — resync. */
	async function syncAfterReady(threadId: string): Promise<void> {
		if (open && activeThreadId === threadId) {
			await loadMessages(threadId, true);
		}
		try {
			const fresh = await api.chat.threads(roomCode);
			// Keep live unread deltas if they arrived after the response.
			threads = fresh.map((freshThread) => {
				const current = threads.find((t) => t.thread_id === freshThread.thread_id);
				return current !== undefined && current.unread_count > freshThread.unread_count
					? { ...freshThread, unread_count: current.unread_count }
					: freshThread;
			});
		} catch {
			// Unread badges resync on the next successful poll/event.
		}
	}

	// --- visibility-return reconnect (owner rule) -------------------------------------

	function onVisibility(): void {
		if (document.visibilityState !== 'visible') return;
		for (const [threadId, rt] of runtimes) {
			if (rt.stopped || rt.socket !== null) continue;
			if (socketStatus[threadId] !== 'retrying') continue;
			if (rt.timer !== null) clearTimeout(rt.timer);
			rt.timer = null;
			rt.backoffIndex = 0;
			connectThread(threadId);
		}
	}

	$effect(() => {
		document.addEventListener('visibilitychange', onVisibility);
		return () => document.removeEventListener('visibilitychange', onVisibility);
	});

	function stopAll(): void {
		for (const rt of runtimes.values()) {
			rt.stopped = true;
			if (rt.timer !== null) clearTimeout(rt.timer);
			if (rt.typingTimer !== null) clearTimeout(rt.typingTimer);
			rt.socket?.close();
			rt.socket = null;
		}
		runtimes.clear();
		if (notifyTimer !== null) clearTimeout(notifyTimer);
	}

	// --- drawer ----------------------------------------------------------------------

	function openThread(threadId: string): void {
		if (threads.find((t) => t.thread_id === threadId) === undefined) return;
		open = true;
		activeThreadId = threadId;
		notification = null;
		uploadError = null;
		composerError = null;
		hapticImpact('light');
		void openAndSync(threadId);
	}

	function switchThread(threadId: string): void {
		if (threadId === activeThreadId) return;
		if (threads.find((t) => t.thread_id === threadId) === undefined) return;
		activeThreadId = threadId;
		uploadError = null;
		composerError = null;
		hapticSelect();
		void openAndSync(threadId);
	}

	function closeDrawer(): void {
		open = false;
		lightbox = null;
		hapticSelect();
	}

	/**
	 * EVERY open/switch refetches the thread history (review I-1: a message
	 * that arrived while its socket was down would otherwise stay invisible
	 * behind a cached list, and POST /read would flip it read server-side
	 * without it ever being displayed). The read receipt fires only when the
	 * fresh view actually shows the unread messages.
	 */
	async function openAndSync(threadId: string): Promise<void> {
		const cached = historyState[threadId] !== undefined;
		const fresh = await loadMessages(threadId, cached);
		if (!fresh) return; // stale or empty view — never mark unseen messages read
		const thread = threads.find((t) => t.thread_id === threadId);
		if (thread !== undefined && thread.unread_count > 0) void markRead(threadId);
	}

	/**
	 * Fetch one thread's history. `silent` revalidates behind the cached list
	 * (no loading flash; a failure keeps the cached view). On success the
	 * thread's unread badge is reconciled from the fresh list — the server's
	 * own definition of unread (incoming messages with read_at still null).
	 */
	async function loadMessages(threadId: string, silent = false): Promise<boolean> {
		if (!silent) historyState[threadId] = 'loading';
		try {
			const list = await api.chat.messages(threadId);
			messagesByThread[threadId] = list;
			historyState[threadId] = 'ready';
			const unread = list.filter((m) => m.sender !== 'me' && m.read_at === null).length;
			threads = threads.map((t) =>
				t.thread_id === threadId ? { ...t, unread_count: unread } : t
			);
			return true;
		} catch {
			if (!silent) historyState[threadId] = 'error';
			return false;
		}
	}

	async function markRead(threadId: string): Promise<void> {
		try {
			await api.chat.markRead(threadId);
			threads = threads.map((t) => (t.thread_id === threadId ? { ...t, unread_count: 0 } : t));
		} catch {
			// Idempotent server-side; the badge resyncs on the next refresh.
		}
	}

	// --- composer ----------------------------------------------------------------------

	function onDraftInput(): void {
		composerError = null;
		const threadId = activeThreadId;
		if (threadId === null || socketStatus[threadId] !== 'open') return;
		const now = Date.now();
		if (now - lastTypingSent < TYPING_THROTTLE_MS) return;
		lastTypingSent = now;
		runtimes.get(threadId)?.socket?.typing();
	}

	function onDraftKeydown(event: KeyboardEvent): void {
		if (event.key === 'Enter') {
			event.preventDefault();
			void send();
		}
	}

	async function send(): Promise<void> {
		const threadId = activeThreadId;
		if (threadId === null || !canSend) return;
		const socket = runtimes.get(threadId)?.socket ?? null;
		if (socket === null) return;
		const body = draft.trim();
		composerError = null;
		try {
			socket.send(body, stagedImage);
			draft = '';
			stagedImage = null;
			hapticSelect();
		} catch (err) {
			composerError =
				err instanceof Error && err.message.includes('2000')
					? 'Сообщение длиннее 2000 символов — сократите его.'
					: 'Не удалось отправить — попробуйте ещё раз.';
			hapticNotification('error');
		}
	}

	async function onImagePick(event: Event): Promise<void> {
		const input = event.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (file === undefined) return;
		uploading = true;
		uploadError = null;
		try {
			const { url } = await api.wishlist.uploadImage(file);
			stagedImage = url;
		} catch (err) {
			uploadError = uploadErrorMessage(err);
			hapticNotification('error');
		} finally {
			uploading = false;
		}
	}

	// --- notification ---------------------------------------------------------------------

	function notify(message: string): void {
		notification = message;
		if (notifyTimer !== null) clearTimeout(notifyTimer);
		notifyTimer = setTimeout(() => (notification = null), NOTIFY_SHOW_MS);
	}

	// --- a11y: dialog focus trap + Escape ------------------------------------------------

	$effect(() => {
		if (!open) return;
		focusFirstIn(dialogEl);
		function onKey(event: KeyboardEvent): void {
			if (lightbox !== null) {
				if (event.key === 'Escape' || event.key === 'Tab') event.preventDefault();
				if (event.key === 'Escape') lightbox = null;
				return;
			}
			if (event.key === 'Escape') {
				closeDrawer();
				return;
			}
			if (dialogEl !== null && handleTabTrap(dialogEl, event)) event.preventDefault();
		}
		window.addEventListener('keydown', onKey);
		return () => window.removeEventListener('keydown', onKey);
	});

	// Keep the newest message in view while the drawer is open.
	$effect(() => {
		if (!open || activeThreadId === null) return;
		void activeMessages.length;
		void peerTyping[activeThreadId];
		scrollMessagesToBottom();
	});

	function scrollMessagesToBottom(): void {
		const el = messagesEl;
		if (el !== null) el.scrollTop = el.scrollHeight;
	}
</script>

{#if threadsState === 'ready' && threads.length > 0}
	<!-- Closed state: the two thread rows, always on the room screen. -->
	<section class="rounded-card border border-subtle bg-surface p-6">
		<h2 class="flex items-center gap-2 text-sm font-bold uppercase tracking-widest text-secondary">
			<MessageCircle size={16} aria-hidden="true" />
			Анонимные чаты
		</h2>
		<p class="mt-2 text-xs leading-5 text-secondary">
			Спрашивайте подопечного о пожеланиях и отвечайте своему Санте — личность
			Санты скрыта до самого финала.
		</p>
		<ul class="mt-4 flex flex-col gap-2">
			{#each threads as thread (thread.thread_id)}
				<li>
					<button
						type="button"
						onclick={() => openThread(thread.thread_id)}
						class="flex w-full items-center gap-3 rounded-input border border-subtle bg-elevated p-3 text-left transition-colors duration-200 hover:border-accent"
					>
						<span class="flex h-10 w-10 shrink-0 items-center justify-center rounded-pill bg-gold/15 text-gold ring-1 ring-gold/40">
							{#if counterpartAvatar(thread) && !avatarBroken[thread.thread_id]}
								<img
									src={counterpartAvatar(thread)}
									alt=""
									class="h-10 w-10 rounded-pill object-cover"
									onerror={() => (avatarBroken[thread.thread_id] = true)}
								/>
							{:else}
								<Gift size={18} aria-hidden="true" />
							{/if}
						</span>
						<span class="min-w-0 flex-1">
							<span class="block truncate text-sm font-bold text-primary">
								{counterpartLabel(thread)}
							</span>
							<span class="mt-0.5 block text-xs text-secondary">
								{ROLE_LABELS[thread.role]} · {ROLE_HINTS[thread.role]}
							</span>
						</span>
						<span class="flex shrink-0 items-center gap-2">
							{#if thread.unread_count > 0}
								<span
									class="mono inline-flex h-6 min-w-6 items-center justify-center rounded-pill bg-accent px-1.5 text-xs font-bold text-on-accent"
									aria-label="{thread.unread_count} непрочитанных"
								>
									{thread.unread_count}
								</span>
							{/if}
							<MessageCircle size={16} class="text-secondary" aria-hidden="true" />
						</span>
					</button>
				</li>
			{/each}
		</ul>
	</section>
{:else if threadsState === 'loading'}
	<section class="rounded-card border border-subtle bg-surface p-6">
		<p class="flex items-center gap-2 text-sm text-secondary">
			<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
			Загружаем анонимные чаты…
		</p>
	</section>
{:else if threadsState === 'error'}
	<section class="rounded-card border border-subtle bg-surface p-6">
		<p class="text-sm text-secondary">Чаты недоступны — сервис не ответил.</p>
		<button
			type="button"
			onclick={() => void loadThreads()}
			class="mt-3 inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-elevated px-3 py-1.5 text-xs font-bold text-primary"
		>
			Повторить
		</button>
	</section>
{/if}

{#if open && activeThread !== null}
	<!-- mb-0: Tailwind v4's space-y-* (the room page rhythm) sets
	     margin-block-end on every non-last child; a fixed overlay must not
	     inherit it or the drawer floats above the viewport bottom. -->
	<div class="fixed inset-0 z-50 mb-0 flex items-end justify-center">
		<button
			type="button"
			class="absolute inset-0 bg-base/80 backdrop-blur-sm"
			aria-label="Закрыть чат"
			onclick={closeDrawer}
		></button>
		<div
			bind:this={dialogEl}
			role="dialog"
			aria-modal="true"
			aria-label="Анонимный чат"
			tabindex="-1"
			class="relative flex h-[50dvh] w-full flex-col overflow-hidden rounded-t-card border border-subtle bg-surface sm:mx-auto sm:max-w-[560px] sm:h-[70dvh]"
		>
			<!-- Thread switcher: exactly the two roles a drawn participant has. -->
			<header class="flex items-center justify-between gap-2 border-b border-subtle px-3 py-2">
				<div class="flex gap-2" role="group" aria-label="Выбор чата">
					{#each threads as thread (thread.thread_id)}
						<button
							type="button"
							onclick={() => switchThread(thread.thread_id)}
							aria-pressed={thread.thread_id === activeThreadId}
							class="rounded-btn border px-3 py-1.5 text-xs font-bold transition-colors duration-200 {thread.thread_id === activeThreadId
								? 'border-accent bg-accent/10 text-primary'
								: 'border-subtle bg-elevated text-secondary hover:text-primary'}"
						>
							{ROLE_LABELS[thread.role]}
							{#if thread.unread_count > 0}
								<span class="mono ml-1 inline-flex h-4 min-w-4 items-center justify-center rounded-pill bg-accent px-1 text-[10px] font-bold text-on-accent">
									{thread.unread_count}
								</span>
							{/if}
						</button>
					{/each}
				</div>
				<button
					type="button"
					onclick={closeDrawer}
					aria-label="Закрыть"
					class="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-pill border border-subtle bg-elevated text-secondary transition-colors duration-200 hover:text-primary"
				>
					<X size={18} aria-hidden="true" />
				</button>
			</header>

			<!-- Counterpart identity, rendered exactly as the API returned it:
			     the masked santa object on the giftee side, the real card on
			     the santa side. -->
			<div class="flex items-center gap-3 border-b border-subtle px-4 py-3">
				<span class="flex h-10 w-10 shrink-0 items-center justify-center rounded-pill bg-gold/15 text-gold ring-1 ring-gold/40">
					{#if counterpartAvatar(activeThread) && !avatarBroken[activeThread.thread_id]}
						<img
							src={counterpartAvatar(activeThread)}
							alt=""
							class="h-10 w-10 rounded-pill object-cover"
							onerror={() => (avatarBroken[activeThread.thread_id] = true)}
						/>
					{:else}
						<Gift size={18} aria-hidden="true" />
					{/if}
				</span>
				<div class="min-w-0 flex-1">
					<p class="truncate text-sm font-extrabold text-primary">{counterpartLabel(activeThread)}</p>
					<p class="text-xs text-secondary" aria-live="polite">
						{#if activeThreadId !== null && peerTyping[activeThreadId]}
							<span class="font-bold text-gold">печатает…</span>
						{:else}
							{ROLE_HINTS[activeThread.role]}
						{/if}
					</p>
				</div>
			</div>

			<!-- History (REST) + live events (WS). -->
			<div bind:this={messagesEl} class="flex-1 overflow-y-auto">
				{#if activeHistory === 'loading'}
					<p class="flex items-center gap-2 p-4 text-sm text-secondary">
						<LoaderCircle size={16} class="animate-spin" aria-hidden="true" />
						Загружаем переписку…
					</p>
				{:else if activeHistory === 'error'}
					<p class="p-4 text-sm text-secondary">Переписка недоступна — сервис не ответил.</p>
					{#if activeThreadId !== null}
						<button
							type="button"
							onclick={() => void openAndSync(activeThreadId)}
							class="mx-4 inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-elevated px-3 py-1.5 text-xs font-bold text-primary"
						>
							Повторить
						</button>
					{/if}
				{:else if activeMessages.length === 0}
					<p class="px-4 py-6 text-center text-sm leading-6 text-secondary">
						Сообщений пока нет — напишите первым: спросите о пожеланиях или
						подскажите, что дарить неудобно.
					</p>
				{:else}
					<div class="flex flex-col gap-2 p-3">
						{#each activeMessages as message (message.message_id)}
							<div class="flex {message.sender === 'me' ? 'justify-end' : 'justify-start'}">
								<div
									class="max-w-[82%] rounded-card px-3.5 py-2 {message.sender === 'me'
										? 'bg-accent text-on-accent'
										: 'border border-subtle bg-elevated text-primary'}"
								>
									{#if message.image_url}
										<button
											type="button"
											onclick={() => (lightbox = message.image_url)}
											aria-label="Открыть изображение полностью"
											class="mb-1 block overflow-hidden rounded-input"
										>
											<img
												src={message.image_url}
												alt="Изображение в сообщении"
												loading="lazy"
												onload={scrollMessagesToBottom}
												class="max-h-64 w-auto max-w-full object-cover"
											/>
										</button>
									{/if}
									{#if message.body}
										<p class="whitespace-pre-wrap break-words text-sm leading-5">{message.body}</p>
									{/if}
									<p class="mt-1 flex items-center justify-end gap-1 text-[10px] {message.sender === 'me' ? 'text-on-accent/80' : 'text-secondary'}">
										<span class="mono">{timeOf(message.created_at)}</span>
										{#if message.sender === 'me'}
											<span
												aria-label={message.read_at === null ? 'отправлено' : 'прочитано'}
												title={message.read_at === null ? 'отправлено' : 'прочитано'}
												class="inline-flex items-center"
											>
												{#if message.read_at === null}
													<Check size={12} aria-hidden="true" />
												{:else}
													<CheckCheck size={12} aria-hidden="true" />
												{/if}
											</span>
										{/if}
									</p>
								</div>
							</div>
						{/each}
					</div>
				{/if}
				{#if activeThreadId !== null && peerTyping[activeThreadId]}
					<div class="flex justify-start px-3 pb-3" aria-hidden="true">
						<span class="rounded-card border border-subtle bg-elevated px-3 py-1.5">
							<span class="typing-dots inline-flex items-center gap-1">
								<span></span><span></span><span></span>
							</span>
						</span>
					</div>
				{/if}
			</div>

			<!-- Composer. -->
			<div class="border-t border-subtle p-3">
				{#if stagedImage !== null}
					<div class="mb-2 flex items-center gap-3 rounded-input border border-subtle bg-elevated p-2">
						<img src={stagedImage} alt="Фото для отправки" class="h-12 w-12 rounded-input object-cover" />
						<p class="mono min-w-0 flex-1 truncate text-xs text-secondary">{stagedImage}</p>
						<button
							type="button"
							onclick={() => (stagedImage = null)}
							aria-label="Убрать фото"
							class="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-pill border border-subtle bg-surface text-secondary transition-colors duration-200 hover:text-primary"
						>
							<X size={14} aria-hidden="true" />
						</button>
					</div>
				{/if}
				{#if uploading}
					<p class="mb-2 flex items-center gap-2 text-xs text-secondary">
						<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
						Загружаем фото…
					</p>
				{/if}
				<form
					onsubmit={(event) => {
						event.preventDefault();
						void send();
					}}
					class="flex items-end gap-2"
					novalidate
				>
					<label class="sr-only" for="chat-attach">Прикрепить фото</label>
					<input
						id="chat-attach"
						type="file"
						accept="image/jpeg,image/png,image/webp"
						class="hidden"
						onchange={(event) => void onImagePick(event)}
					/>
					<button
						type="button"
						onclick={() => document.getElementById('chat-attach')?.click()}
						disabled={uploading}
						aria-label="Прикрепить фото"
						title="Прикрепить фото"
						class="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-btn border border-subtle bg-elevated text-secondary transition-colors duration-200 hover:text-primary disabled:opacity-50"
					>
						{#if uploading}
							<LoaderCircle size={18} class="animate-spin" aria-hidden="true" />
						{:else}
							<ImagePlus size={18} aria-hidden="true" />
						{/if}
					</button>
					<label class="sr-only" for="chat-draft">Сообщение</label>
					<input
						id="chat-draft"
						bind:value={draft}
						oninput={onDraftInput}
						onkeydown={onDraftKeydown}
						maxlength="2000"
						autocomplete="off"
						placeholder="Сообщение…"
						class="min-w-0 flex-1 rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
					/>
					<button
						type="submit"
						disabled={!canSend}
						aria-label="Отправить"
						title="Отправить"
						class="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-btn bg-accent text-on-accent transition-colors duration-200 disabled:opacity-50"
					>
						<SendHorizontal size={18} aria-hidden="true" />
					</button>
				</form>
				{#if activeHint !== null}
					<p class="mt-1.5 text-[11px] leading-4 text-secondary">{activeHint}</p>
				{/if}
				{#if uploadError}
					<p role="alert" class="mt-1.5 text-[11px] leading-4 text-accent">{uploadError}</p>
				{/if}
				{#if composerError}
					<p role="alert" class="mt-1.5 text-[11px] leading-4 text-accent">{composerError}</p>
				{/if}
			</div>
		</div>
	</div>
{/if}

{#if lightbox !== null}
	<div class="fixed inset-0 z-[70] mb-0 flex items-center justify-center p-4">
		<button
			type="button"
			class="absolute inset-0 bg-base/80 backdrop-blur-sm"
			aria-label="Закрыть изображение"
			onclick={() => (lightbox = null)}
		></button>
		<img src={lightbox} alt="Изображение из чата" class="relative max-h-[86dvh] max-w-full rounded-card" />
	</div>
{/if}

{#if notification !== null}
	<div
		role="status"
		class="fixed bottom-4 left-1/2 z-[60] mb-0 -translate-x-1/2 rounded-pill border border-subtle bg-surface px-4 py-2 text-center text-xs font-bold text-primary"
	>
		{notification}
	</div>
{/if}

<style>
	/* Three quiet dots for the peer's typing state — theme tokens only. */
	.typing-dots span {
		display: block;
		width: 5px;
		height: 5px;
		border-radius: 9999px;
		background: var(--text-secondary);
		animation: typing-bounce 1.2s ease-in-out infinite;
	}

	.typing-dots span:nth-child(2) {
		animation-delay: 0.15s;
	}

	.typing-dots span:nth-child(3) {
		animation-delay: 0.3s;
	}

	@keyframes typing-bounce {
		0%,
		60%,
		100% {
			transform: translateY(0);
			opacity: 0.5;
		}
		30% {
			transform: translateY(-3px);
			opacity: 1;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.typing-dots span {
			animation: none;
		}
	}
</style>
