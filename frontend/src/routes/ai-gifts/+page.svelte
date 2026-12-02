<script lang="ts">
	import AiConciergeModal from '$lib/components/AiConciergeModal.svelte';
	import { ArrowRight } from 'lucide-svelte';
</script>

<svelte:head>
	<title>ИИ-Санта — подбор подарков · Wenyro</title>
	<meta name="description" content="Бесплатный подбор подарков от ИИ-Санты: опишите получателя и получите 5 идей с ссылками на Ozon и Wildberries." />
</svelte:head>

<div class="stagger space-y-6">
	<header class="rounded-card border border-subtle bg-surface p-6 sm:p-8">
		<h1 class="text-2xl font-extrabold text-primary sm:text-3xl">Идеи подарков от ИИ-Санты</h1>
		<p class="mt-2 max-w-prose text-sm leading-6 text-secondary">
			Бесплатный публичный подборщик: опишите получателя, интересы и бюджет — ИИ-Санта
			предложит 5 идей реальных подарков с примерными ценами и кнопками поиска на Ozon
			и Wildberries. Без регистрации: 3 подбора в день.
		</p>
	</header>

	<!-- Inline mode: the concierge form + result cards live in the shared
	     component (rooms reuse it as a modal from Stage 14 on). -->
	<AiConciergeModal />

	<!-- Conversion CTA → the room creation flow on the main page. -->
	<section class="rounded-card border border-gold/40 bg-surface p-6">
		<div class="flex flex-col gap-4 sm:flex-row sm:items-center">
			<div class="flex-1">
				<h2 class="text-base font-extrabold text-primary">Подарок выбран? Запустите Тайного Санту!</h2>
				<p class="mt-1 max-w-prose text-sm leading-6 text-secondary">
					Соберите друзей или коллег в комнату с жребием, бюджетом и анонимным чатом —
					создание занимает минуту.
				</p>
			</div>
			<a
				href="/#create-room"
				class="inline-flex shrink-0 items-center justify-center gap-2 rounded-btn bg-accent px-5 py-2.5 text-sm font-bold text-on-accent"
			>
				Запустить Тайного Санту
				<ArrowRight size={18} aria-hidden="true" />
			</a>
		</div>
	</section>
</div>
