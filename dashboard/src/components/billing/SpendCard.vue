<script setup lang="ts">
import { Button, Skeleton, TabButtons } from 'frappe-ui'
import { BarChart } from 'frappe-ui/charts'
import { computed } from 'vue'
import BillingCard from '@/components/billing/BillingCard.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import {
	BILLING_REPORT_MONTHS,
	type useBillingReports,
} from '@/composables/useBillingReports'
import { useThemeColor } from '@/composables/useThemeColor'
import { compactMoney, money } from '@/lib/format'

interface Props {
	reports: ReturnType<typeof useBillingReports>
}

const props = defineProps<Props>()
const { forecast } = useBillingOverview()

const MIN_MONTHS = 3
const SKELETON_BARS = ['h-1/2', 'h-2/5', 'h-3/5', 'h-2/3', 'h-3/4', 'h-1/2']

const MONTH_OPTIONS = BILLING_REPORT_MONTHS.map((option) => ({
	...option,
	label: `${option.value}M`,
}))

const months = computed({
	get: () => props.reports.months.value,
	set: (value: number) => {
		props.reports.months.value = value
	},
})

const history = computed(() => props.reports.history.data)
const loading = computed(() => !history.value && !props.reports.history.error)
const currency = computed(() => props.reports.currency.value)

const stats = computed(() =>
	[
		{ label: 'Invoiced', value: history.value?.total ?? 0, show: true },
		{
			label: 'Average per invoiced month',
			value: props.reports.average.value,
			show: (history.value?.invoice_count ?? 0) > 1,
		},
	].filter(({ show }) => show),
)

const chartRows = computed(() => {
	const rows = history.value?.months ?? []

	// Before tax, like the invoiced bars.
	const accrued = Number(
		forecast.data?.measured ?? forecast.data?.subtotal ?? 0,
	)

	return rows.map((row, index) => {
		const isCurrent = index === rows.length - 1

		return {
			month: row.month.endsWith('-01') ? row.month.slice(0, 4) : row.label,
			invoiced: isCurrent ? null : row.subtotal,
			current: isCurrent ? Math.max(row.subtotal, accrued) : null,
		}
	})
})

const visibleRows = computed(() => {
	const firstSpend = chartRows.value.findIndex(
		(row) => (row.invoiced ?? row.current ?? 0) > 0,
	)

	return chartRows.value.slice(
		Math.max(0, Math.min(firstSpend, chartRows.value.length - MIN_MONTHS)),
	)
})

const seriesKeys = ['invoiced', 'current']

const themeColor = useThemeColor()

const seriesConfig = computed(() => {
	const outline = themeColor('surface-gray-7')

	return {
		invoiced: { label: 'Invoiced', color: themeColor('surface-gray-9') },
		current: {
			label: 'This cycle',
			color: outline,
			echartOptions: {
				itemStyle: {
					color: themeColor('surface-gray-4'),
					borderColor: outline,
					borderWidth: 1.5,
				},
			},
		},
	}
})

// Nothing invoiced in the period and nothing accrued this cycle: a chart would be all zeros.
const hasSpend = computed(
	() =>
		!loading.value &&
		chartRows.value.some((row) => (row.invoiced ?? row.current ?? 0) > 0),
)
</script>

<template>
	<BillingCard title="Spend">
		<template #action>
			<div class="flex items-center gap-2">
				<TabButtons v-model="months" size="sm" :options="MONTH_OPTIONS" />
				<!-- A period with no invoices exports an empty file. -->
				<Button
					v-if="(history?.invoice_count ?? 0) > 0"
					size="xs"
					icon="lucide-download"
					label="Export CSV"
					:href="reports.exportUrl('spend')"
				/>
			</div>
		</template>

		<template v-if="loading">
			<div class="flex flex-wrap gap-x-10 gap-y-2">
				<div
					v-for="stat in stats"
					:key="stat.label"
					class="flex flex-col gap-2"
				>
					<Skeleton class="h-3 w-24 rounded-4" />
					<Skeleton class="h-4.5 w-28 rounded-4" />
				</div>
			</div>

			<div
				class="mt-2 flex min-h-52 flex-1 items-end justify-around border-b border-outline-gray-1"
			>
				<Skeleton
					v-for="(height, index) in SKELETON_BARS"
					:key="index"
					class="w-8 rounded-t-2"
					:class="height"
				/>
			</div>
		</template>

		<div
			v-else-if="!history"
			class="flex items-center justify-between gap-3 rounded-5 px-4 py-3"
		>
			<p class="text-p-sm text-ink-gray-6">Couldn't load your spend.</p>
			<Button label="Retry" @click="reports.reload()" />
		</div>

		<EmptyState
			v-else-if="!hasSpend"
			icon="lucide-chart-column"
			:title="`No spend in the last ${months} months`"
			:description="
					months < 12
						? 'Pick a longer period to see earlier spend.'
						: 'Your spend, payments and tax show here after your first invoice.'
				"
		/>

		<template v-else>
			<dl class="flex flex-wrap gap-x-10 gap-y-2">
				<div
					v-for="stat in stats"
					:key="stat.label"
					class="flex flex-col gap-1"
				>
					<dt class="text-sm text-ink-gray-6">{{ stat.label }}</dt>

					<dd class="text-xl-semibold tabular-nums text-ink-gray-9">
						{{ money(stat.value, currency) }}
					</dd>
				</div>
			</dl>

			<BarChart
				class="spend-bars mt-2 min-h-52 min-w-0 flex-1"
				:data="visibleRows"
				x="month"
				:y="seriesKeys"
				stacked
				:series-config="seriesConfig"
				:y-axis="{
						format: (value: number) => compactMoney(value, currency),
						echartOptions: { splitNumber: 3 },
					}"
			/>
		</template>
	</BillingCard>
</template>

<style scoped>
.spend-bars :deep([data-slot="chart-legend"] button:last-child .rounded-full) {
	border: 1.5px solid var(--surface-gray-7);
	background: var(--surface-gray-4) !important;
}
</style>
