<script setup lang="ts">
import { Skeleton, TabButtons } from 'frappe-ui'
import { DonutChart } from 'frappe-ui/charts'
import { computed, ref, watch } from 'vue'
import LoadError from '@/components/common/LoadError.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useIsMobile } from '@/composables/useIsMobile'
import { useThemeColor } from '@/composables/useThemeColor'
import { compactMoney, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { BillingLine } from '@/types/billing'

const { forecast, currency } = useBillingOverview()
const isBelowXl = useIsMobile(1280)
const isRedrawn = ref(false)

watch(isBelowXl, () => {
	isRedrawn.value = true
})
const themeColor = useThemeColor()

const MAX_SLICES = 4
const SLICE_COLORS = [
	'surface-blue-7',
	'surface-violet-7',
	'surface-cyan-7',
	'surface-gray-5',
]

const groupBy = ref<'product' | 'project'>('product')
const groupOptions = [
	{ value: 'product', label: __('Product') },
	{ value: 'project', label: __('Project') },
]

const loading = computed(() => !forecast.data && !forecast.error)
const failed = computed(() => Boolean(forecast.error && !forecast.data))

const productOf = (line: BillingLine) => {
	if (line.server_id || line.server) return __('Servers')

	return line.kind === 'Plan' ? line.item : line.resource_type || line.item
}

const projectOf = (line: BillingLine) => line.project_title || __('Unassigned')

const groups = computed(() => {
	const labelOf = groupBy.value === 'product' ? productOf : projectOf
	const totals = new Map<string, number>()

	for (const line of forecast.data?.line_items ?? []) {
		const label = labelOf(line)

		totals.set(label, (totals.get(label) ?? 0) + Number(line.amount || 0))
	}

	return Array.from(totals, ([label, amount]) => ({ label, amount }))
		.filter((group) => group.amount > 0)
		.sort((a, b) => b.amount - a.amount)
})

const total = computed(() =>
	groups.value.reduce((sum, group) => sum + group.amount, 0),
)

const slices = computed(() => {
	const isLong = groups.value.length > MAX_SLICES
	const kept = isLong ? groups.value.slice(0, MAX_SLICES - 1) : groups.value
	const keptTotal = kept.reduce((sum, group) => sum + group.amount, 0)
	const shown = isLong
		? [...kept, { label: __('Other'), amount: total.value - keptTotal }]
		: kept

	return shown.map((group, index) => ({
		...group,
		percent: (group.amount / total.value) * 100,
		color: themeColor(SLICE_COLORS[index]),
	}))
})

const bodyClass =
	'flex flex-1 flex-col justify-evenly gap-3 lg:flex-row lg:items-center lg:gap-8 xl:flex-col xl:items-stretch xl:gap-3'
const listClass = 'flex flex-col lg:flex-1 xl:flex-none'

const ringOptions = computed(() => ({
	animation: !isRedrawn.value,
	series: [
		{
			type: 'pie',
			radius: ['73%', '90%'],
			padAngle: 1.5,
			itemStyle: { borderRadius: 3 },
			label: { show: false },
			emphasis: { scaleSize: 4 },
			data: slices.value.map((slice) => ({
				name: slice.label,
				value: slice.amount,
				itemStyle: { color: slice.color },
			})),
		},
	],
}))
</script>

<template>
	<section
		class="flex min-w-0 flex-col gap-4 rounded-6 border border-outline-gray-1.5 bg-surface-base p-4 lg:order-last lg:col-span-2 xl:order-none xl:col-span-1"
	>
		<header class="flex h-5 items-center justify-between gap-2">
			<h2 class="text-lg-semibold text-ink-gray-9">{{ __('Breakdown') }}</h2>

			<TabButtons
				v-if="loading || slices.length"
				v-model="groupBy"
				size="sm"
				:options="groupOptions"
			/>
		</header>

		<div v-if="loading" :class="bodyClass">
			<div
				class="m-auto my-2 size-32 animate-pulse rounded-full border-8 border-outline-gray-2"
			/>

			<div :class="listClass">
				<div
					v-for="index in MAX_SLICES"
					:key="index"
					class="flex items-center gap-2.5 py-2 last:pb-0"
				>
					<Skeleton class="size-2 rounded-1" />
					<Skeleton class="mb-0.5 mr-auto mt-1 h-3 w-24 rounded-4" />
					<Skeleton class="h-3 w-24 rounded-4" />
				</div>
			</div>
		</div>

		<LoadError
			v-else-if="failed"
			:message="__('Couldn\'t load this month\'s charges.')"
			@retry="forecast.reload()"
		/>

		<p v-else-if="!slices.length" class="text-p-sm text-ink-gray-6">
			{{ __('Nothing is being billed this cycle yet.') }}
		</p>

		<div v-else :class="bodyClass">
			<DonutChart
				:key="String(isBelowXl)"
				class="donut !h-36 !w-36 shrink-0 self-center xl:!h-auto xl:max-h-52 xl:min-h-36 xl:!w-52 xl:flex-1"
				:data="slices"
				category="label"
				value="amount"
				:center-label="__('Before tax')"
				:palette="slices.map((slice) => slice.color)"
				:format="(value: number) => money(value, currency)"
				:echart-options="ringOptions"
			>
				<template #center="{ value, label }">
					<p class="flex flex-col items-center gap-1">
						<span class="text-xl-semibold tabular-nums text-ink-gray-9">
							{{ compactMoney(value, currency) }}
						</span>

						<span class="max-w-full truncate text-xs text-ink-gray-6">
							{{ label }}
						</span>
					</p>
				</template>
			</DonutChart>

			<ul :class="listClass">
				<li
					v-for="slice in slices"
					:key="slice.label"
					class="flex items-center gap-2.5 py-2 text-base text-ink-gray-8 last:pb-0"
				>
					<span
						class="size-2 shrink-0 rounded-1"
						:style="{ backgroundColor: slice.color }"
						aria-hidden="true"
					/>

					<span class="min-w-0 flex-1 truncate">{{ slice.label }}</span>

					<span class="w-12 text-right text-sm tabular-nums text-ink-gray-6">
						{{ slice.percent.toFixed(1) }}%
					</span>

					<span class="tabular-nums">{{ money(slice.amount, currency) }}</span>
				</li>
			</ul>
		</div>
	</section>
</template>

<style scoped>
.donut :deep([data-slot="chart-legend"]) {
	display: none;
}
</style>
