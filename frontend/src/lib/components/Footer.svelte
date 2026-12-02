<script lang="ts">
	/**
	 * Compliance footer — rendered in +layout.svelte, so EVERY route carries
	 * the three legal links and the support contact (Stage 13 owner
	 * directive). Full legal texts live under /legal/*.
	 */
	import { FileText, Mail, Receipt, ShieldCheck, Wallet } from 'lucide-svelte';

	interface LegalLink {
		href: string;
		label: string;
		icon: typeof FileText;
	}

	const legalLinks: LegalLink[] = [
		{ href: '/pricing', label: 'Тарифы', icon: Receipt },
		{ href: '/legal/terms', label: 'Условия', icon: FileText },
		{ href: '/legal/privacy', label: 'Конфиденциальность', icon: ShieldCheck },
		{ href: '/legal/refund', label: 'Возврат', icon: Wallet }
	];

	const year = new Date().getFullYear();
</script>

<footer class="border-t border-subtle">
	<div class="mx-auto max-w-[480px] px-4 py-6 text-center text-xs text-secondary md:max-w-[1040px]">
		<nav aria-label="Юридическая информация и поддержка" class="flex flex-wrap items-center justify-center gap-x-6 gap-y-2">
			{#each legalLinks as link (link.href)}
				<a
					href={link.href}
					class="inline-flex items-center gap-1.5 underline-offset-4 transition-colors duration-200 hover:text-primary hover:underline"
				>
					<link.icon size={14} aria-hidden="true" />
					{link.label}
				</a>
			{/each}
			<a
				href="mailto:support@wenyro.com"
				class="inline-flex items-center gap-1.5 underline-offset-4 transition-colors duration-200 hover:text-primary hover:underline"
			>
				<Mail size={14} aria-hidden="true" />
				Поддержка: support@wenyro.com
			</a>
		</nav>
		<p class="mt-4">© {year} Wenyro — тайный Санта для команд, друзей и семей</p>
	</div>
</footer>
