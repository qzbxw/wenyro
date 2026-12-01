<script lang="ts">
	import { Wallet } from 'lucide-svelte';

	interface RefundSection {
		heading: string;
		paragraphs: string[];
		list?: string[];
	}

	const sections: RefundSection[] = [
		{
			heading: '1. Что можно вернуть',
			paragraphs: [
				'Wenyro возвращает оплату платного тарифа комнаты, если заказ на 100% не использован: комната создана, но платные функции тарифа не задействованы — жребий в платной комнате не проводился, повышенные лимиты (участники, ограничения, подсказки ИИ) не расходовались.'
			],
			list: [
				'Тариф оплачен, и комната не перешла на платные функции: жребий не проводился, платные лимиты не использованы — возврат 100% суммы.',
				'Тариф активирован и использован (жребий проведён, лимиты расходовались) — возврат не производится; тариф привязан к комнате и привязан к её жизненному циклу.',
				'Промо-акции и скидки: неиспользованный промо-заказ возвращается в оплаченной сумме; сам промо-код после возврата считается использованным и не восстанавливается.'
			]
		},
		{
			heading: '2. Как запросить возврат',
			paragraphs: [
				'Напишите на support@wenyro.com со слова «Возврат» и укажите: идентификатор заказа (из чека платёжного провайдера) или код комнаты, способ и дату оплаты, контакт для ответа. Мы рассмотрим обращение и переведём возврат тем же способом, которым была произведена оплата.'
			],
			list: [
				'Мы подтверждаем получение обращения и проверяем статус использования тарифа.',
				'Решение принимается в течение 10 календарных дней с момента получения обращения.',
				'Деньги возвращаются на исходный способ оплаты; сроки зачисления зависят от банка или платёжного провайдера.'
			]
		},
		{
			heading: '3. Когда возврат невозможен',
			paragraphs: [
				'Возврат невозможен, если платные функции тарифа фактически использованы: в платной комнате проведён жребий, добавлены участники сверх бесплатного лимита, израсходованы повышенные подсказки ИИ или активны ограничения жребия платного уровня. Возвраты также не применяются к бесплатным функциям сервиса — с них не взимается плата.'
			]
		},
		{
			heading: '4. Контакты',
			paragraphs: [
				'Все вопросы по возвратам и оплате: support@wenyro.com. Укажите код комнаты и данные заказа — это ускорит проверку.'
			]
		}
	];
</script>

<svelte:head>
	<title>Возврат · Wenyro</title>
	<meta name="description" content="Порядок возврата оплаты за неиспользованные тарифы Wenyro." />
</svelte:head>

<div class="mx-auto max-w-prose">
	<article class="rounded-card border border-subtle bg-surface p-6 sm:p-8">
		<header>
			<span class="inline-flex items-center gap-2 rounded-pill bg-elevated px-3 py-1 text-xs font-bold text-secondary ring-1 ring-subtle">
				<Wallet size={14} class="text-success" aria-hidden="true" />
				Юридическая информация
			</span>
			<h1 class="mt-4 text-2xl font-extrabold text-primary sm:text-3xl">Возврат оплаты</h1>
			<p class="mt-2 text-sm text-secondary">
				Порядок возврата по тарифам комнат, которые не были использованы.
			</p>
		</header>

		<div class="mt-6 flex flex-col gap-6">
			{#each sections as section (section.heading)}
				<section>
					<h2 class="text-base font-bold text-primary">{section.heading}</h2>
					{#each section.paragraphs as paragraph}
						<p class="mt-2 text-sm leading-6 text-secondary">{paragraph}</p>
					{/each}
					{#if section.list}
						<ul class="mt-2 list-disc space-y-1.5 pl-5 text-sm leading-6 text-secondary">
							{#each section.list as entry}
								<li>{entry}</li>
							{/each}
						</ul>
					{/if}
				</section>
			{/each}
		</div>

		<p class="mt-8 border-t border-subtle pt-4 text-xs text-secondary">
			Это рабочая редакция документа. Окончательный текст будет опубликован после
			юридической проверки владельцем сервиса.
		</p>
	</article>
</div>
