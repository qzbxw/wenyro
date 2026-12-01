<script lang="ts">
	/**
	 * GiftCard — the santa's reveal card, rendered strictly from the
	 * GET /rooms/{code}/my-assignment payload (zero-leak: no field the
	 * backend did not send is ever displayed, and nothing is computed
	 * from other sources).
	 *
	 * Status switcher («Выбираю → Купил → Вручил») PATCHes
	 * /rooms/{code}/my-status optimistically and rolls back on failure.
	 *
	 * «Найти на Ozon / WB» buttons on each wish are CLIENT-BUILT search
	 * links from the item title, mirroring the exact URL formats the
	 * backend itself uses for AI ideas (app/services/ai_concierge.py:
	 * OZON_URL_PREFIX + urlencode({"text": q}),
	 * WB_URL_PREFIX + urlencode({"search": q})) — the wishlist item
	 * itself only ever carries one optional product url.
	 */

	import { api, ApiError, type GiftStatus, type MyAssignment } from '$lib/api';
	import { formatRub } from '$lib/format';
	import { hapticNotification, hapticSelect } from '$lib/telegram';
	import {
		Check,
		ExternalLink,
		Gift,
		Heart,
		Image as ImageIcon,
		LoaderCircle,
		Package,
		ShoppingBag,
		Sparkles
	} from 'lucide-svelte';

	type Props = {
		roomCode: string;
		assignment: MyAssignment;
		/** My gift_status from my own participant card (rooms.py carries it). */
		initialStatus: GiftStatus;
		onStatusChange?: (status: GiftStatus) => void;
		onOpenAi: () => void;
	};

	let { roomCode, assignment, initialStatus, onStatusChange, onOpenAi }: Props = $props();

	const STATUS_FLOW: Array<{ value: GiftStatus; label: string }> = [
		{ value: 'pending', label: 'Выбираю' },
		{ value: 'bought', label: 'Купил' },
		{ value: 'gifted', label: 'Вручил' }
	];

	let status = $state<GiftStatus>('pending');
	let statusSaving = $state(false);
	let statusError = $state<string | null>(null);

	// initialStatus comes from the participant card (rooms.py); applied on
	// mount and whenever the parent refreshes the room card.
	$effect(() => {
		status = initialStatus;
	});

	const receiver = $derived(assignment.receiver);
	const wishlist = $derived(receiver.wishlist);

	function initials(name: string): string {
		const parts = name.trim().split(/\s+/).filter(Boolean);
		const first = parts[0]?.slice(0, 1).toUpperCase() ?? '?';
		const second = parts[1]?.slice(0, 1).toUpperCase() ?? '';
		return first + second || '?';
	}

	function ozonSearch(title: string): string {
		return `https://www.ozon.ru/search/?text=${encodeURIComponent(title)}`;
	}

	function wbSearch(title: string): string {
		return `https://www.wildberries.ru/catalog/0/search.aspx?search=${encodeURIComponent(title)}`;
	}

	async function setStatus(next: GiftStatus): Promise<void> {
		if (statusSaving || next === status) return;
		const previous = status;
		status = next; // optimistic — the switch must feel instant
		statusError = null;
		statusSaving = true;
		hapticSelect();
		try {
			const response = await api.rooms.patchMyStatus(roomCode, next);
			status = response.gift_status;
			onStatusChange?.(status);
			hapticNotification('success');
		} catch (err) {
			status = previous; // rollback
			statusError =
				err instanceof ApiError && err.status === 409
					? 'Статус можно менять только после жеребьёвки.'
					: 'Не удалось сохранить статус — сервис недоступен, попробуйте ещё раз.';
			hapticNotification('error');
		} finally {
			statusSaving = false;
		}
	}
</script>

<article class="rounded-card border border-subtle bg-surface p-5 sm:p-6">
	<header class="flex items-center gap-4">
		{#if receiver.avatar_url}
			<img src={receiver.avatar_url} alt="" class="h-14 w-14 shrink-0 rounded-pill object-cover ring-1 ring-subtle" />
		{:else}
			<span class="flex h-14 w-14 shrink-0 items-center justify-center rounded-pill bg-elevated text-xl font-extrabold text-primary ring-1 ring-subtle">
				{initials(receiver.display_name)}
			</span>
		{/if}
		<div class="min-w-0">
			<h2 class="truncate text-lg font-extrabold text-primary">{receiver.display_name}</h2>
			<p class="mt-0.5 flex items-center gap-1.5 text-xs text-secondary">
				<Gift size={14} aria-hidden="true" />
				Ваш подопечный в этой комнате
			</p>
		</div>
	</header>

	<div class="mt-5">
		<div class="flex flex-wrap items-center justify-between gap-2">
			<h3 class="text-xs font-bold uppercase tracking-widest text-secondary">Вишлист подопечного</h3>
			<button
				type="button"
				onclick={onOpenAi}
				class="inline-flex items-center gap-1.5 rounded-btn border border-gold bg-gold/15 px-3 py-1.5 text-xs font-bold text-primary transition-colors duration-200 hover:border-gold"
			>
				<Sparkles size={14} class="text-gold" aria-hidden="true" />
				ИИ-Санта: подбери подарок
			</button>
		</div>

		{#if wishlist.length === 0}
			<p class="mt-3 rounded-input border border-dashed border-subtle bg-elevated px-4 py-5 text-center text-sm leading-6 text-secondary">
				Подопечный пока не оставил пожеланий. Спросите в анонимном чате или доверьтесь ИИ-Санте.
			</p>
		{:else}
			<ul class="mt-3 flex flex-col gap-3">
				{#each wishlist as wish, index (index)}
					<li class="flex gap-3 rounded-input border border-subtle bg-elevated p-3">
						<span class="flex h-12 w-12 shrink-0 items-center justify-center rounded-input bg-surface text-secondary ring-1 ring-subtle">
							{#if wish.url}
								<a href={wish.url} target="_blank" rel="noopener noreferrer" aria-label="{wish.title ?? 'пожелание'}: открыть ссылку" class="flex items-center text-secondary transition-colors duration-200 hover:text-primary">
									<ExternalLink size={18} aria-hidden="true" />
								</a>
							{:else}
								<ImageIcon size={18} aria-hidden="true" />
							{/if}
						</span>
						<div class="min-w-0 flex-1">
							<p class="truncate text-sm font-bold text-primary">{wish.title ?? 'Пожелание'}</p>
							<div class="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-secondary">
								{#if wish.price_rub !== null}
									<span class="mono font-semibold">{formatRub(wish.price_rub)}</span>
								{/if}
								{#if wish.comment}
									<span class="truncate">{wish.comment}</span>
								{/if}
							</div>
							{#if wish.title}
								<div class="mt-2 flex flex-wrap gap-2">
									<a
										href={ozonSearch(wish.title)}
										target="_blank"
										rel="noopener noreferrer"
										class="inline-flex items-center gap-1 rounded-pill border border-subtle bg-surface px-2.5 py-1 text-[11px] font-bold text-primary transition-colors duration-200 hover:border-accent"
									>
										<ShoppingBag size={12} aria-hidden="true" />
										Ozon
									</a>
									<a
										href={wbSearch(wish.title)}
										target="_blank"
										rel="noopener noreferrer"
										class="inline-flex items-center gap-1 rounded-pill border border-subtle bg-surface px-2.5 py-1 text-[11px] font-bold text-primary transition-colors duration-200 hover:border-accent"
									>
										<Package size={12} aria-hidden="true" />
										WB
									</a>
								</div>
							{/if}
						</div>
					</li>
				{/each}
			</ul>
		{/if}
	</div>

	<div class="mt-5 rounded-input border border-subtle bg-elevated p-3">
		<p class="text-xs font-bold text-secondary">Статус вашего подарка</p>
		<div class="mt-2 flex gap-2" role="group" aria-label="Статус подарка">
			{#each STATUS_FLOW as step (step.value)}
				<button
					type="button"
					onclick={() => void setStatus(step.value)}
					disabled={statusSaving}
					aria-pressed={status === step.value}
					class="flex flex-1 items-center justify-center gap-1.5 rounded-btn border px-2 py-2 text-xs font-bold transition-colors duration-200 disabled:opacity-50 {status === step.value
						? 'border-accent bg-accent text-on-accent'
						: 'border-subtle bg-surface text-secondary hover:text-primary'}"
				>
					{#if status === step.value && !statusSaving}
						<Check size={14} aria-hidden="true" />
					{:else if statusSaving && status === step.value}
						<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
					{:else if step.value === 'gifted'}
						<Heart size={14} aria-hidden="true" class="opacity-70" />
					{/if}
					{step.label}
				</button>
			{/each}
		</div>
		{#if statusError}
			<p role="alert" class="mt-2 text-xs text-accent">{statusError}</p>
		{/if}
	</div>
</article>
