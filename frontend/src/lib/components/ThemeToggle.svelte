<script lang="ts">
	import { Heart, Moon, Sun, TreePine } from 'lucide-svelte';
	import { theme, type ThemeName } from '$lib/stores/theme.svelte';
	import { hapticSelect } from '$lib/telegram';

	const LABELS: Record<ThemeName, string> = {
		midnight_velvet: 'Midnight Velvet',
		frosted_porcelain: 'Frosted Porcelain',
		nordic_pine: 'Nordic Pine',
		cupid_rose: 'Cupid Rose'
	};

	function next(): void {
		theme.cycle();
		hapticSelect();
	}
</script>

<button
	type="button"
	onclick={next}
	aria-label="Тема: {LABELS[theme.current]}. Переключить"
	title="Тема: {LABELS[theme.current]}"
	class="inline-flex h-9 w-9 items-center justify-center rounded-pill border border-subtle bg-elevated text-secondary transition-colors duration-200 hover:text-primary"
>
	{#if theme.current === 'midnight_velvet'}
		<Moon size={18} />
	{:else if theme.current === 'frosted_porcelain'}
		<Sun size={18} />
	{:else if theme.current === 'nordic_pine'}
		<TreePine size={18} />
	{:else}
		<Heart size={18} />
	{/if}
</button>
