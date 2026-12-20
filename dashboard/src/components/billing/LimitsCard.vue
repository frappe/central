<script setup lang="ts">
import { Badge, Button, Skeleton, Tooltip } from 'frappe-ui'
import { computed, ref } from 'vue'
import AddMethodDialog from '@/components/AddMethodDialog.vue'
import TranslatedText from '@/components/common/TranslatedText.vue'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useCapabilities } from '@/composables/useCapabilities'
import { useSpendingLimits } from '@/composables/useSpendingLimits'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

defineEmits<{ openTiers: [] }>()

const {
	tier,
	currency,
	current,
	spendingLimit,
	runningMonthly,
	limitFailed,
	hasActiveMethod,
	nextLevel,
	limitRatio,
	resourcesUsed,
	resourceRatio,
	requirementsFor,
	levels,
	reloadAfterMethodAdded,
} = useSpendingLimits()

const { complete, requireSetup } = useBillingSetup()
const { canManageBilling } = useCapabilities()

const loading = computed(() => !tier.data && !tier.error)
const nearLimit = computed(() => limitRatio.value >= 0.8)
// A manual limit applies even when the team has no tier yet.
const hasLimit = computed(
	() => Boolean(current.value) || spendingLimit.value > 0,
)
const setupLabel = computed(() =>
	complete.value ? 'Add payment method' : 'Add billing details',
)

const nextTierRows = computed(() => {
	const level = nextLevel.value

	if (!level) {
		return [
			{
				icon: 'lucide-trending-up',
				label: __('Next tier'),
				value: __("You're on the highest tier"),
			},
		]
	}

	const limit = money(level.max_spend, currency.value, {
		trimTrailingZeros: true,
	})

	return [
		{
			icon: 'lucide-trending-up',
			label: __('Next: {0} tier', [level.tier]),
			value: level.max_resource_count
				? __('{0} a month · {1} resources', [limit, level.max_resource_count])
				: __('{0} a month', [limit]),
		},
		{
			icon: 'lucide-lock',
			label: __('To unlock'),
			value: requirementsFor(level)
				.filter(({ met }) => !met)
				.map(({ text }) => text)
				.join(' · '),
		},
	].filter(({ value }) => value)
})

const listClass = 'flex flex-1 flex-col divide-y divide-outline-gray-1'
const rowClass = 'flex flex-1 items-center gap-3 py-2.5'
const iconClass =
	'grid size-7 shrink-0 place-items-center rounded-4 bg-surface-gray-2 text-ink-gray-7'
const textClass = 'mr-auto flex min-w-0 flex-col gap-1'
const valueClass = 'text-base-medium text-ink-gray-9'
const trackClass =
	'h-1 w-16 shrink-0 overflow-hidden rounded-1 bg-surface-gray-3'

const showAddMethod = ref(false)

const startFirstTier = () => {
	if (requireSetup()) showAddMethod.value = true
}
</script>

<template>
	<section
		class="flex flex-col gap-2 rounded-6 border border-outline-gray-1.5 bg-surface-base px-4 pt-4"
	>
		<header class="flex h-5 items-center gap-2.5">
			<h2 class="text-base-semibold text-ink-gray-9">{{ __('Limits') }}</h2>

			<Badge v-if="current" :label="__('{0} tier', [current.tier])" />

			<Button
				v-if="current"
				class="-mr-2 ml-auto"
				variant="ghost"
				:label="__('See tiers')"
				@click="$emit('openTiers')"
			/>
		</header>

		<div v-if="loading" :class="listClass">
			<div v-for="index in 4" :key="index" :class="rowClass">
				<Skeleton class="size-7 rounded-4" />

				<div class="flex flex-col gap-2 py-1">
					<Skeleton class="h-3 w-28 rounded-4" />
					<Skeleton class="h-3 w-40 rounded-4" />
				</div>
			</div>
		</div>

		<div
			v-else-if="limitFailed"
			class="flex flex-col items-start gap-3 pb-4 pt-2"
		>
			<p class="text-p-sm text-ink-gray-6">
				{{ __("Couldn't load your spending limit.") }}
			</p>

			<Button
				v-if="canManageBilling && !hasActiveMethod"
				variant="solid"
				:label="setupLabel"
				@click="startFirstTier"
			/>
		</div>

		<div
			v-else-if="!hasLimit"
			class="flex flex-col items-start gap-3 pb-4 pt-2"
		>
			<p class="text-p-sm text-ink-gray-6">
				Add a payment method to start on the
				{{ levels[0]?.tier }}
				tier. You only pay for what you use, and your limit rises as your
				payment history grows.
			</p>

			<Button
				v-if="canManageBilling"
				variant="solid"
				:label="setupLabel"
				@click="startFirstTier"
			/>
		</div>

		<dl v-else :class="listClass">
			<div :class="rowClass">
				<span :class="iconClass">
					<span class="lucide-gauge size-4" aria-hidden="true" />
				</span>

				<div :class="textClass">
					<Tooltip
						:text="__('What everything running now costs a month, before tax, against your spending limit.')"
					>
						<dt class="text-sm text-ink-gray-6">
							{{ __('Monthly cost, before tax') }}
						</dt>
					</Tooltip>

					<dd class="text-base tabular-nums text-ink-gray-6">
						<TranslatedText :text="__('{0} of {1}')">
							<template #0>
								<span :class="[valueClass, { '!text-ink-amber-8': nearLimit }]">
									{{ money(runningMonthly, currency, { trimTrailingZeros: true }) }}
								</span>
							</template>

							<template #1>
								{{ money(spendingLimit, currency, { trimTrailingZeros: true }) }}
							</template>
						</TranslatedText>
					</dd>
				</div>

				<div :class="trackClass">
					<div
						class="h-full"
						:class="nearLimit ? 'bg-surface-amber-5' : 'bg-surface-gray-10'"
						:style="{ width: `${limitRatio * 100}%` }"
					/>
				</div>
			</div>

			<div v-if="current?.max_resource_count != null" :class="rowClass">
				<span :class="iconClass">
					<span class="lucide-server size-4" aria-hidden="true" />
				</span>

				<div :class="textClass">
					<dt class="text-sm text-ink-gray-6">{{ __('Resources') }}</dt>

					<dd class="text-base tabular-nums text-ink-gray-6">
						<TranslatedText :text="__('{0} of {1}')">
							<template #0>
								<span :class="valueClass">{{ resourcesUsed }}</span>
							</template>

							<template #1>
								{{ current.max_resource_count }}
							</template>
						</TranslatedText>
					</dd>
				</div>

				<div :class="trackClass">
					<div
						class="h-full bg-surface-gray-10"
						:style="{ width: `${resourceRatio * 100}%` }"
					/>
				</div>
			</div>

			<template v-if="current">
				<div v-for="row in nextTierRows" :key="row.label" :class="rowClass">
					<span :class="iconClass">
						<span class="size-4" :class="row.icon" aria-hidden="true" />
					</span>

					<div :class="textClass">
						<dt class="text-sm text-ink-gray-6">{{ row.label }}</dt>

						<dd class="text-base tabular-nums text-ink-gray-7">
							{{ row.value }}
						</dd>
					</div>
				</div>
			</template>
		</dl>

		<AddMethodDialog v-model="showAddMethod" @done="reloadAfterMethodAdded" />
	</section>
</template>
