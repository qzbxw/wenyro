<script lang="ts">
	import { Snowflake } from 'lucide-svelte';
	import { snow } from '$lib/stores/snow.svelte';
	import { hapticSelect } from '$lib/telegram';

	function toggle(): void {
		snow.toggle();
		hapticSelect();
	}
</script>

<button
	type="button"
	onclick={toggle}
	aria-pressed={snow.enabled}
	aria-label={snow.enabled ? 'Снег включён. Выключить' : 'Снег выключен. Включить'}
	title={snow.enabled ? 'Снег: включён' : 'Снег: выключен'}
	class="inline-flex h-9 w-9 items-center justify-center rounded-pill border border-subtle bg-elevated transition-colors duration-200 hover:text-primary {snow.enabled ? 'text-primary' : 'text-secondary'}"
>
	<Snowflake size={18} />
</button>
