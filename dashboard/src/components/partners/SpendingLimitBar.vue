<script setup lang="ts">
import { Alert } from 'frappe-ui'
import { computed } from 'vue'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

interface SpendingLimitBarProps {
	/** The monthly run rate the limit counts, before tax. */
	used: number
	/** The monthly limit, before tax. 0 is no limit. */
	limit: number
	currency: string
	/** What the used amount is, after the amount: "a month in use". */
	usedLabel: string
	/** The warning near the limit, given the amount still free. */
	warning?: (left: string) => string
}

const props = defineProps<SpendingLimitBarProps>()

const amount = (value: number) =>
	money(value, props.currency, { trimTrailingZeros: true })

const percent = computed(() =>
	props.limit > 0 ? Math.min(100, (props.used / props.limit) * 100) : 0,
)
const left = computed(() => amount(Math.max(0, props.limit - props.used)))

// Near the limit the next server may not fit, so it warns before it blocks.
const isNearLimit = computed(() => percent.value >= 80)
const barColor = computed(() => {
	if (percent.value >= 100) return 'bg-surface-red-5'
	if (isNearLimit.value) return 'bg-surface-amber-5'
	return 'bg-surface-gray-7'
})
</script>

<template>
	<div v-if="limit > 0" class="flex flex-col gap-1.5">
		<div
			class="flex flex-wrap items-center justify-between gap-x-3 text-p-sm tabular-nums"
		>
			<span class="text-ink-gray-7">
				{{ __('{0} {1}', [amount(used), usedLabel]) }}
			</span>
			<span class="text-ink-gray-5">
				{{ __('{0} left of {1}', [left, amount(limit)]) }}
			</span>
		</div>
		<div
			class="h-1.5 w-full overflow-hidden rounded-full bg-surface-gray-3"
			role="progressbar"
			:aria-valuenow="Math.round(percent)"
			aria-valuemin="0"
			aria-valuemax="100"
			:aria-label="usedLabel"
		>
			<div
				:class="['h-full rounded-full', barColor]"
				:style="{ width: `${percent}%` }"
			/>
		</div>
		<Alert
			v-if="warning && isNearLimit"
			class="mt-1.5"
			theme="amber"
			:title="__('{0}% of the limit is in use', [Math.round(percent)])"
			:description="warning(left)"
		/>
	</div>
</template>
