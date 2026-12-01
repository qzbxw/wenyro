<script lang="ts">
	/**
	 * AI Santa concierge — the shared suggest form + idea cards.
	 *
	 * Used inline on /ai-gifts (no props) and, from Stage 14 on, as a modal
	 * inside rooms: pass `onClose` to get the overlay-dialog shell, and
	 * `roomCode` to switch to POST /rooms/{code}/ai-suggest (room-level
	 * rate limits: 3/day free, 30/day paid) instead of the public
	 * POST /ai/suggest (3/day per IP).
	 */
	import { api, ApiError, type AiIdea } from '$lib/api';
	import { focusFirstIn, handleTabTrap } from '$lib/focus';
	import { formatRub } from '$lib/format';
	import { hapticNotification } from '$lib/telegram';
	import { LoaderCircle, Package, ShoppingBag, Sparkles, X } from 'lucide-svelte';

	type Props = {
		roomCode?: string;
		onClose?: () => void;
		/** Stage 14: prefill «Кому дарим» from the giftee's card (rooms only). */
		initialProfile?: string;
	};

	let { roomCode, onClose, initialProfile }: Props = $props();

	const isRoomMode = $derived(roomCode !== undefined);

	let profile = $state('');
	let interestsRaw = $state('');
	let budgetMinRaw = $state('');
	let budgetMaxRaw = $state('');
	let loading = $state(false);
	let formError = $state<string | null>(null);
	let ideas = $state<AiIdea[]>([]);
	/** The role=dialog shell (modal mode) — focus trap target. */
	let dialogEl = $state<HTMLElement | null>(null);

	// Prefill arrives via a mount effect: the modal is recreated per open,
	// so this runs exactly once per dialog instance.
	$effect(() => {
		profile = initialProfile ?? '';
	});

	// Modal shell keyboard handling: Escape closes, Tab stays inside the
	// dialog, and focus lands in the form on open (a11y carry-in, Stage 14).
	$effect(() => {
		if (onClose === undefined) return;
		focusFirstIn(dialogEl);
		function onKey(event: KeyboardEvent): void {
			if (event.key === 'Escape') {
				onClose?.();
				return;
			}
			if (dialogEl !== null && handleTabTrap(dialogEl, event)) event.preventDefault();
		}
		window.addEventListener('keydown', onKey);
		return () => window.removeEventListener('keydown', onKey);
	});

	/** Integer ₽ or null; rejects fractions/negatives/garbage. */
	function parseBudget(raw: string): number | null {
		if (raw.trim() === '') return null;
		const value = Number.parseInt(raw, 10);
		return Number.isFinite(value) && value >= 0 && String(value) === raw.trim() ? value : null;
	}

	/** Comma/semicolon-separated interests → max 10 entries, else null. */
	function parseInterests(raw: string): string[] | null {
		const parts = raw
			.split(/[,;]/)
			.map((part) => part.trim())
			.filter((part) => part.length > 0);
		return parts.length > 10 ? null : parts;
	}

	function aiErrorMessage(err: unknown): string {
		if (err instanceof ApiError) {
			if (err.status === 429) {
				// The counter resets at UTC midnight; retry_after_seconds tells
				// how long is left — a plain «приходите завтра» keeps it honest.
				return err.retryAfterSeconds !== null && err.retryAfterSeconds > 0
					? `Лимит подбора на сегодня исчерпан — приходите завтра (примерно через ${Math.max(1, Math.ceil(err.retryAfterSeconds / 3600))} ч).`
					: 'Лимит подбора на сегодня исчерпан — приходите завтра.';
			}
			if (err.status === 503 && err.detail === 'ai_disabled') {
				return 'ИИ-Санта сейчас недоступен — сервис включён не на этом сервере. Загляните позже.';
			}
			if (err.status === 502) {
				return 'ИИ-Санта занят и не ответил — попробуйте ещё раз через минуту.';
			}
			if (err.status === 422) {
				return 'Проверьте поля: описание до 2000 символов, бюджет — целые числа, интересов не больше 10.';
			}
			return 'Не получилось подобрать подарки. Попробуйте ещё раз.';
		}
		return 'Сервис недоступен — проверьте соединение и попробуйте ещё раз.';
	}

	async function submitSuggest(event: SubmitEvent): Promise<void> {
		event.preventDefault();
		if (loading) return;

		const recipientProfile = profile.trim();
		if (recipientProfile.length === 0) {
			formError = 'Опишите получателя — это главное поле формы.';
			return;
		}
		const budgetMin = parseBudget(budgetMinRaw);
		const budgetMax = parseBudget(budgetMaxRaw);
		if (budgetMin === null || budgetMax === null) {
			formError = 'Укажите бюджет «от» и «до» — целые числа в рублях.';
			return;
		}
		if (budgetMax < budgetMin) {
			formError = 'Максимальный бюджет не может быть меньше минимального.';
			return;
		}
		const interests = parseInterests(interestsRaw);
		if (interests === null) {
			formError = 'Не больше 10 интересов — объедините похожие.';
			return;
		}

		loading = true;
		formError = null;
		try {
			const body = { recipient_profile: recipientProfile, interests, budget_min: budgetMin, budget_max: budgetMax };
			const response = isRoomMode && roomCode !== undefined
				? await api.ai.roomSuggest(roomCode, body)
				: await api.ai.suggest(body);
			ideas = response.ideas;
			hapticNotification('success');
		} catch (err) {
			formError = aiErrorMessage(err);
			hapticNotification('error');
		} finally {
			loading = false;
		}
	}
</script>

{#snippet concierge()}
	<header class="flex items-start justify-between gap-3 p-4 pb-0 sm:p-6 sm:pb-0">
		<div class="flex items-center gap-3">
			<span class="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-pill bg-gold/15 text-gold ring-1 ring-gold/40">
				<Sparkles size={20} aria-hidden="true" />
			</span>
			<div>
				<h2 class="text-base font-extrabold text-primary">ИИ-Санта</h2>
				<p class="text-xs text-secondary">
					{isRoomMode ? 'подбор подарков для комнаты' : 'бесплатный подбор — без входа, 3 запроса в день'}
				</p>
			</div>
		</div>
		{#if onClose}
			<button
				type="button"
				onclick={onClose}
				aria-label="Закрыть"
				class="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-pill border border-subtle bg-elevated text-secondary transition-colors duration-200 hover:text-primary"
			>
				<X size={18} aria-hidden="true" />
			</button>
		{/if}
	</header>

	<form onsubmit={submitSuggest} class="flex flex-col gap-4 p-4 pt-4 sm:p-6 sm:pt-4">
		<div class="flex flex-col gap-2">
			<label for="ai-profile" class="text-xs font-bold text-secondary">Кому дарим</label>
			<textarea
				id="ai-profile"
				bind:value={profile}
				required
				maxlength="2000"
				rows="3"
				placeholder="Например: сестра 27 лет, любит кофе, йогу и уютные свитеры"
				class="w-full resize-y rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
			></textarea>
		</div>

		<div class="flex flex-col gap-2">
			<label for="ai-interests" class="text-xs font-bold text-secondary">Интересы (через запятую, до 10)</label>
			<input
				id="ai-interests"
				bind:value={interestsRaw}
				placeholder="кофе, настольные игры, растениеводство"
				class="w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:text-secondary"
			/>
		</div>

		<fieldset class="flex flex-col gap-2">
			<legend class="text-xs font-bold text-secondary">Бюджет, ₽</legend>
			<div class="grid grid-cols-2 gap-3">
				<div class="flex flex-col gap-1.5">
					<label for="ai-budget-min" class="text-xs text-secondary">от</label>
					<input
						id="ai-budget-min"
						bind:value={budgetMinRaw}
						inputmode="numeric"
						required
						pattern="[0-9]+"
						placeholder="500"
						class="mono w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
					/>
				</div>
				<div class="flex flex-col gap-1.5">
					<label for="ai-budget-max" class="text-xs text-secondary">до</label>
					<input
						id="ai-budget-max"
						bind:value={budgetMaxRaw}
						inputmode="numeric"
						required
						pattern="[0-9]+"
						placeholder="3000"
						class="mono w-full rounded-input border border-subtle bg-elevated px-3 py-2 text-sm text-primary placeholder:font-sans placeholder:text-secondary"
					/>
				</div>
			</div>
		</fieldset>

		{#if formError}
			<p role="alert" class="rounded-input border border-accent/40 bg-accent/10 px-3 py-2 text-xs text-primary">
				{formError}
			</p>
		{/if}

		<button
			type="submit"
			disabled={loading}
			class="inline-flex items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent disabled:opacity-50"
		>
			{#if loading}
				<LoaderCircle size={18} class="animate-spin" aria-hidden="true" />
				Ищем идеи…
			{:else}
				<Sparkles size={18} aria-hidden="true" />
				Подобрать подарки
			{/if}
		</button>
		{#if isRoomMode}
			<p class="text-xs text-secondary">
				Лимиты комнаты: 3 подбора в день на бесплатном тарифе, 30 — на платном.
			</p>
		{/if}
	</form>

	{#if ideas.length > 0}
		<div class="grid gap-3 p-4 pt-0 sm:grid-cols-2 sm:p-6 sm:pt-0">
			{#each ideas as idea, index (idea.title + index)}
				<article class="flex flex-col gap-3 rounded-card border border-subtle bg-elevated p-4">
					<div>
						<h3 class="text-sm font-bold text-primary">{idea.title}</h3>
						<p class="mt-2 text-xs leading-5 text-secondary">{idea.why_fits}</p>
					</div>
					<div class="flex items-center justify-between gap-2">
						<span class="mono text-sm font-semibold text-primary">≈ {formatRub(idea.estimated_price_rub)}</span>
						<div class="flex gap-2">
							<a
								href={idea.ozon_url}
								target="_blank"
								rel="noopener noreferrer"
								class="inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-1.5 text-xs font-bold text-primary transition-colors duration-200 hover:border-accent"
							>
								<ShoppingBag size={14} aria-hidden="true" />
								Ozon
							</a>
							<a
								href={idea.wb_url}
								target="_blank"
								rel="noopener noreferrer"
								class="inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-1.5 text-xs font-bold text-primary transition-colors duration-200 hover:border-accent"
							>
								<Package size={14} aria-hidden="true" />
								WB
							</a>
						</div>
					</div>
				</article>
			{/each}
		</div>
	{/if}
{/snippet}

{#if onClose}
	<div class="fixed inset-0 z-50 flex items-end justify-center sm:items-center sm:p-4">
		<!-- A real button, not a div: the backdrop stays keyboard/screen-reader reachable. -->
		<button
			type="button"
			class="absolute inset-0 bg-base/80 backdrop-blur-sm"
			aria-label="Закрыть подбор"
			onclick={onClose}
		></button>
		<div
			bind:this={dialogEl}
			role="dialog"
			aria-modal="true"
			aria-label="ИИ-Санта: подбор подарков"
			tabindex="-1"
			class="relative max-h-[88dvh] w-full overflow-y-auto rounded-t-card border border-subtle bg-surface sm:max-w-[480px] sm:rounded-card"
		>
			{@render concierge()}
		</div>
	</div>
{:else}
	<section class="rounded-card border border-subtle bg-surface">
		{@render concierge()}
	</section>
{/if}
