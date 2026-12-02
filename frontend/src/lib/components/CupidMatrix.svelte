<script lang="ts">
	/**
	 * CupidMatrix — the organizer's visual rule builder (cupid/director rooms).
	 *
	 * Backend contract (rooms.py): POST /rooms/{code}/constraints creates a
	 * force («Свести») or exclude («Запретить») rule, DELETE (with the same
	 * body) removes it, and Stage 16A added the organizer-only read
	 * GET /rooms/{code}/constraints (403 not_organizer / 404 room_not_found)
	 * — the matrix loads the saved rules from it on mount, so a reload shows
	 * the real server state, not an empty session draft. The room page only
	 * renders this component with organizer evidence; a 403 here (evidence
	 * was stale) shows a quiet «нет доступа» line instead of an error.
	 *
	 * After every successful change the parent re-runs validate-draw
	 * (onChanged) — the server validates its OWN saved state, which is
	 * always current because changes are applied, not queued.
	 */

	import { api, ApiError, type ParticipantCard, type PlanCode } from '$lib/api';
	import { drawErrorMessage } from '$lib/drawErrors';
	import { hapticSelect } from '$lib/telegram';
	import { Ban, Heart, LoaderCircle, Minus, X } from 'lucide-svelte';

	type Props = {
		roomCode: string;
		participants: ParticipantCard[];
		planCode: PlanCode;
		/** Page-owned live validator state, re-run after each change. */
		validation: {
			kind: 'checking' | 'valid' | 'invalid' | 'unknown';
			message: string | null;
		};
		onChanged: () => void;
		/** 402 tariff gate → the page opens UpgradeModal with the plan highlighted. */
		onUpgradeRequired: (plan: PlanCode, feature: string) => void;
	};

	let { roomCode, participants, planCode, validation, onChanged, onUpgradeRequired }: Props =
		$props();

	interface DraftRule {
		type: 'force' | 'exclude';
		giver: string;
		receiver: string;
	}

	/** Server truth (loaded from GET constraints, then mirrored on each call). */
	let rules = $state<DraftRule[]>([]);
	let loadState = $state<'loading' | 'ready' | 'forbidden' | 'error'>('loading');
	let selected = $state<{ giver: string; receiver: string } | null>(null);
	/** `${giver}>${receiver}` keys with an in-flight request. */
	let busyPair = $state<string | null>(null);
	let panelError = $state<string | null>(null);

	$effect(() => {
		void loadRules();
	});

	async function loadRules(): Promise<void> {
		loadState = 'loading';
		try {
			const { constraints } = await api.rooms.listConstraints(roomCode);
			rules = constraints.map((row) => ({
				type: row.constraint_type,
				giver: row.giver_participant_id,
				receiver: row.receiver_participant_id
			}));
			loadState = 'ready';
		} catch (err) {
			if (err instanceof ApiError && err.status === 403) {
				// Stale organizer evidence — the matrix stays, but without rules.
				loadState = 'forbidden';
			} else {
				loadState = 'error';
			}
			rules = [];
		}
	}

	const nameOf = (id: string): string | null =>
		participants.find((p) => p.participant_id === id)?.display_name ?? null;

	function shortName(name: string): string {
		const trimmed = name.trim();
		return trimmed.split(/\s+/)[0] ?? trimmed;
	}

	function initials(name: string): string {
		const parts = name.trim().split(/\s+/).filter(Boolean);
		const first = parts[0]?.slice(0, 1).toUpperCase() ?? '?';
		const second = parts[1]?.slice(0, 1).toUpperCase() ?? '';
		return (first + second) || '?';
	}

	function ruleFor(giver: string, receiver: string): DraftRule | undefined {
		return rules.find((r) => r.giver === giver && r.receiver === receiver);
	}

	function selectCell(giver: string, receiver: string): void {
		selected = { giver, receiver };
		panelError = null;
		hapticSelect();
	}

	// --- constraint API calls ------------------------------------------------

	async function applyRule(type: 'force' | 'exclude'): Promise<void> {
		if (selected === null || busyPair !== null) return;
		const { giver, receiver } = selected;
		busyPair = `${giver}>${receiver}`;
		panelError = null;
		try {
			await api.rooms.addConstraint(roomCode, {
				constraint_type: type,
				giver_participant_id: giver,
				receiver_participant_id: receiver
			});
			rules = [...rules.filter((r) => !(r.giver === giver && r.receiver === receiver)), { type, giver, receiver }];
			onChanged();
			hapticSelect();
		} catch (err) {
			if (err instanceof ApiError && err.status === 402 && err.requiredPlan !== null) {
				// Tariff gate: force needs a paid plan; the free plan allows
				// one exclude per giver (rooms.py _plan_402 carries required_plan).
				onUpgradeRequired(err.requiredPlan, type === 'force' ? 'сводные пары' : 'второй запрет');
				hapticSelect();
			} else if (err instanceof ApiError && err.status === 409 && err.detail === 'constraint_already_exists') {
				// Server truth wins over a stale local mirror.
				rules = [...rules.filter((r) => !(r.giver === giver && r.receiver === receiver)), { type, giver, receiver }];
				panelError = drawErrorMessage(err, nameOf);
			} else {
				panelError = drawErrorMessage(err, nameOf);
			}
		} finally {
			busyPair = null;
		}
	}

	async function removeRule(): Promise<void> {
		if (selected === null || busyPair !== null) return;
		const { giver, receiver } = selected;
		const existing = ruleFor(giver, receiver);
		if (existing === undefined) return;
		busyPair = `${giver}>${receiver}`;
		panelError = null;
		try {
			await api.rooms.deleteConstraint(roomCode, {
				constraint_type: existing.type,
				giver_participant_id: giver,
				receiver_participant_id: receiver
			});
			rules = rules.filter((r) => !(r.giver === giver && r.receiver === receiver));
			onChanged();
			hapticSelect();
		} catch (err) {
			if (err instanceof ApiError && err.status === 404 && err.detail === 'constraint_not_found') {
				// The local mirror was stale — the server already dropped it.
				rules = rules.filter((r) => !(r.giver === giver && r.receiver === receiver));
				onChanged();
			} else {
				panelError = drawErrorMessage(err, nameOf);
			}
		} finally {
			busyPair = null;
		}
	}
</script>

<div class="flex flex-col gap-4">
	<div class="flex flex-wrap items-center gap-2">
		<span class="text-xs font-bold text-secondary">Правила жребия</span>
		{#if validation.kind === 'checking'}
			<span class="inline-flex items-center gap-1.5 text-xs text-secondary">
				<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
				Проверяем…
			</span>
		{:else if validation.kind === 'valid'}
			<span class="inline-flex items-center gap-1.5 rounded-pill bg-success/15 px-3 py-1 text-xs font-bold text-success ring-1 ring-success/40">
				Можно жеребьёвать
			</span>
		{:else if validation.kind === 'invalid'}
			<span role="alert" class="text-xs font-medium text-accent">{validation.message}</span>
		{:else}
			<span class="text-xs text-secondary">Проверка недоступна — попробуйте позже</span>
		{/if}
	</div>

	{#if participants.length === 0}
		<p class="text-xs text-secondary">Участники загружаются…</p>
	{:else}
		<!-- Receiver columns scroll horizontally on narrow Mini App screens. -->
		<div class="overflow-x-auto rounded-input border border-subtle bg-elevated p-2">
			<table class="mx-auto border-separate" style="border-spacing: 4px;">
				<thead>
					<tr>
						<th class="w-20"></th>
						{#each participants as receiver (receiver.participant_id)}
							<th
								scope="col"
								title={receiver.display_name}
								class="w-8 text-center text-[10px] font-bold text-secondary"
							>
								{initials(receiver.display_name)}
							</th>
						{/each}
					</tr>
				</thead>
				<tbody>
					{#each participants as giver (giver.participant_id)}
						<tr>
							<th scope="row" class="max-w-20 truncate pr-1 text-right text-[10px] font-bold text-secondary">
								{shortName(giver.display_name)}
							</th>
							{#each participants as receiver (receiver.participant_id)}
								{@const rule = ruleFor(giver.participant_id, receiver.participant_id)}
								{@const isSelf = giver.participant_id === receiver.participant_id}
								<td class="p-0">
									{#if isSelf}
										<span class="block h-7 w-7 rounded-input border border-dashed border-subtle"></span>
									{:else}
										<button
											type="button"
											onclick={() => selectCell(giver.participant_id, receiver.participant_id)}
											aria-label="{giver.display_name} → {receiver.display_name}"
											title="{giver.display_name} → {receiver.display_name}"
											class="flex h-7 w-7 items-center justify-center rounded-input border transition-colors duration-200 {rule?.type === 'force'
												? 'border-gold bg-gold/20 text-gold'
												: rule?.type === 'exclude'
													? 'border-accent bg-accent/15 text-accent'
													: 'border-subtle bg-surface text-secondary hover:border-accent'} {selected?.giver === giver.participant_id && selected?.receiver === receiver.participant_id
												? 'glow-accent ring-2 ring-accent ring-offset-2 ring-offset-elevated'
												: ''}"
										>
											{#if busyPair === `${giver.participant_id}>${receiver.participant_id}`}
												<LoaderCircle size={14} class="animate-spin" aria-hidden="true" />
											{:else if rule?.type === 'force'}
												<Heart size={14} aria-hidden="true" />
											{:else if rule?.type === 'exclude'}
												<Ban size={14} aria-hidden="true" />
											{:else}
												<Minus size={12} aria-hidden="true" class="opacity-40" />
											{/if}
										</button>
									{/if}
								</td>
							{/each}
						</tr>
					{/each}
				</tbody>
			</table>
		</div>

		{#if selected !== null}
			{@const giverName = nameOf(selected.giver)}
			{@const receiverName = nameOf(selected.receiver)}
			{@const rule = ruleFor(selected.giver, selected.receiver)}
			<div class="rounded-input border border-subtle bg-elevated p-3">
				<div class="flex items-center justify-between gap-2">
					<p class="text-xs font-bold text-primary">
						{giverName ?? '…'} <span class="text-secondary">дарит</span> {receiverName ?? '…'}
					</p>
					<button
						type="button"
						onclick={() => (selected = null)}
						aria-label="Убрать выбор"
						class="inline-flex h-7 w-7 items-center justify-center rounded-pill text-secondary transition-colors duration-200 hover:text-primary"
					>
						<X size={14} aria-hidden="true" />
					</button>
				</div>
				<div class="mt-3 flex flex-wrap gap-2">
					<button
						type="button"
						onclick={() => void applyRule('force')}
						disabled={busyPair !== null || rule?.type === 'force'}
						class="inline-flex items-center gap-1.5 rounded-btn border border-gold bg-gold/15 px-3 py-1.5 text-xs font-bold text-primary disabled:opacity-50"
					>
						<Heart size={14} class="text-gold" aria-hidden="true" />
						{rule?.type === 'force' ? 'Сведено' : 'Свести'}
					</button>
					<button
						type="button"
						onclick={() => void applyRule('exclude')}
						disabled={busyPair !== null || rule?.type === 'exclude'}
						class="inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-1.5 text-xs font-bold text-primary disabled:opacity-50"
					>
						<Ban size={14} class="text-accent" aria-hidden="true" />
						{rule?.type === 'exclude' ? 'Запрещено' : 'Запретить'}
					</button>
					{#if rule !== undefined}
						<button
							type="button"
							onclick={() => void removeRule()}
							disabled={busyPair !== null}
							class="inline-flex items-center gap-1.5 rounded-btn border border-subtle bg-surface px-3 py-1.5 text-xs font-bold text-secondary transition-colors duration-200 hover:text-primary disabled:opacity-50"
						>
							Убрать правило
						</button>
					{/if}
				</div>
				{#if planCode === 'free'}
					<p class="mt-2 text-[11px] leading-4 text-secondary">
						Бесплатный тариф: запрет — один на участника, сводить пары можно после апгрейда.
					</p>
				{/if}
				{#if panelError}
					<p role="alert" class="mt-2 text-xs text-accent">{panelError}</p>
				{/if}
			</div>
		{:else}
			<p class="text-[11px] leading-4 text-secondary">
				Тапните по клетке: строки — кто дарит, столбцы — кому. Серые клетки свободны, золотые —
				сведённые пары, красные — запреты.
			</p>
		{/if}

		{#if loadState === 'loading'}
			<p class="text-[11px] leading-4 text-secondary">Загружаем сохранённые правила…</p>
		{:else if loadState === 'forbidden'}
			<p class="text-[11px] leading-4 text-secondary">
				Нет доступа к списку правил — обновите страницу, чтобы убедиться, что вы организатор.
			</p>
		{:else if loadState === 'error'}
			<button
				type="button"
				onclick={() => void loadRules()}
				class="text-[11px] leading-4 text-secondary underline underline-offset-4 hover:text-primary"
			>
				Не удалось загрузить правила — повторить
			</button>
		{:else if rules.length === 0}
			<p class="text-[11px] leading-4 text-secondary">
				Правил пока нет — выберите клетку и задайте первую пару.
			</p>
		{:else}
			<p class="text-[11px] leading-4 text-secondary">
				Правила сохранены на сервере и останутся после перезагрузки страницы.
			</p>
		{/if}
	{/if}
</div>
