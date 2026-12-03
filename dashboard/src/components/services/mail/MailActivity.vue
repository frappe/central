<script setup lang="ts">
import { Button, LoadingText } from 'frappe-ui'
import { AreaChart, BarChart } from 'frappe-ui/charts'
import { computed } from 'vue'
import { useChartTheme } from '@/composables/useChartTheme'
import {
	ACTIVITY_DAYS,
	type MailActivityTotals,
} from '@/composables/useMailTenant'
import { getErrorMessage } from '@/lib/feedback'
import { compactNumber } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { MailActivityDay } from '@/types/mail'

interface Props {
	/** False while Mailroom does not count mail. Undefined until it answers. */
	tracked?: boolean
	/** One row for each of the last days, oldest first. */
	days: MailActivityDay[]
	totals: MailActivityTotals
	loading: boolean
	error?: unknown
}

const props = defineProps<Props>()

defineEmits<{ retry: [] }>()

const { palette, gridLine, fadedArea } = useChartTheme()

const messageSeries = computed(() => ({
	sent: { label: __('Sent'), color: palette.value[0] },
	received: { label: __('Received'), color: palette.value[1] },
}))

const TRENDS = [
	{ key: 'failed' as const, label: __('Failed to send'), color: 6 },
	{ key: 'spam' as const, label: __('Received as spam'), color: 4 },
]

const trendSeries = computed(() =>
	Object.fromEntries(
		TRENDS.map((trend) => [
			trend.key,
			fadedArea(trend.label, palette.value[trend.color]),
		]),
	),
)

const isEmpty = computed(() =>
	Object.values(props.totals).every((count) => count === 0),
)
</script>

<template>
	<div
		v-if="error && tracked === undefined"
		class="flex items-center justify-between gap-3 rounded-6 border border-outline-gray-1 px-5 py-4"
	>
		<p class="text-p-sm text-ink-gray-6">
			{{ getErrorMessage(error, __("Mail activity couldn't load.")) }}
		</p>
		<Button :label="__('Retry')" @click="$emit('retry')" />
	</div>

	<LoadingText v-else-if="loading" :lines="6" />

	<p
		v-else-if="!tracked || isEmpty"
		class="rounded-6 border border-dashed border-outline-gray-2 px-4 py-12 text-center text-p-sm text-ink-gray-5"
	>
		{{ tracked
				? __('No mail was sent or received in the last {0} days.', [ACTIVITY_DAYS])
				: __('Counts of sent and received mail are not available in this region yet.') }}
	</p>

	<div v-else class="grid gap-4 md:grid-cols-2 md:gap-5">
		<section
			class="flex flex-col gap-2 rounded-6 border border-outline-gray-2 bg-surface-base px-5 pb-3 pt-4 md:col-span-2"
		>
			<header class="flex items-baseline justify-between gap-3">
				<h2 class="text-base-semibold text-ink-gray-8">
					{{ __('Sent and received') }}
				</h2>
				<span class="text-2xl-semibold tabular-nums text-ink-gray-9">
					{{ (totals.sent + totals.received).toLocaleString() }}
				</span>
			</header>

			<div class="h-64">
				<BarChart
					:data="days"
					x="date"
					:y="['sent', 'received']"
					:series-config="messageSeries"
					:y-axis="{ min: 0, format: compactNumber }"
					:echart-options="{ yAxis: { minInterval: 1, splitLine: gridLine } }"
				/>
			</div>
		</section>

		<section
			v-for="trend in TRENDS"
			:key="trend.key"
			class="flex flex-col gap-2 rounded-6 border border-outline-gray-2 bg-surface-base px-5 pb-3 pt-4"
		>
			<header class="flex items-baseline justify-between gap-3">
				<h2 class="text-base-semibold text-ink-gray-8">{{ trend.label }}</h2>
				<span class="text-lg-semibold tabular-nums text-ink-gray-9">
					{{ totals[trend.key].toLocaleString() }}
				</span>
			</header>

			<div class="h-52">
				<AreaChart
					:data="days"
					x="date"
					:y="trend.key"
					:series-config="trendSeries"
					:y-axis="{ min: 0, format: compactNumber }"
					:echart-options="{
						yAxis: { minInterval: 1, splitNumber: 3, splitLine: gridLine },
					}"
				/>
			</div>
		</section>
	</div>
</template>
