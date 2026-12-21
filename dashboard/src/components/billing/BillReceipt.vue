<script setup lang="ts">
import { Badge, dayjs, Skeleton } from 'frappe-ui'
import { computed } from 'vue'
import LoadError from '@/components/common/LoadError.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { shortDate } from '@/lib/date'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

defineEmits<{ open: [] }>()

const tornMask =
	'linear-gradient(#000 0 0) top / 100% calc(100% - 8px) no-repeat, conic-gradient(from -40deg at bottom, #0000, #000 1deg 79deg, #0000 80deg) bottom / 13px 9px round'

const tornEdge = { mask: tornMask, webkitMask: tornMask }

const { forecast, currency } = useBillingOverview()

const data = computed(() => forecast.data)
const loading = computed(() => !data.value && !forecast.error)
const failed = computed(() => Boolean(forecast.error && !data.value))
const projected = computed(() => Number(data.value?.projected_total ?? 0))
const month = computed(() => dayjs(data.value?.period_start).format('MMMM'))
const taxLabel = computed(
	() => data.value?.tax_label || data.value?.tax_type || __('tax'),
)

const change = computed(() => {
	const previous = data.value?.previous_total

	if (!previous) return null

	const percent = (projected.value / previous - 1) * 100

	return `${percent >= 0 ? '+' : '−'}${Math.abs(percent).toFixed(1)}%`
})

const lines = computed(() => [
	{
		label: __('Charges through {0}', [dayjs().format('D MMM')]),
		value: data.value?.measured ?? 0,
	},
	{ label: __('Estimated remaining'), value: data.value?.estimated ?? 0 },
	{ label: taxLabel.value, value: data.value?.tax_amount ?? 0 },
])
</script>

<template>
	<section
		class="flex flex-col gap-4 rounded-t-6 bg-surface-gray-1 px-4 pb-6 pt-4"
		:style="tornEdge"
	>
		<header class="flex h-5 items-center justify-between gap-2">
			<h2 class="flex items-center gap-2 text-lg-semibold text-ink-gray-9">
				<span class="lucide-receipt size-4" aria-hidden="true" />
				{{ month }}
			</h2>

			<Badge :label="__('Unbilled')" />
		</header>

		<template v-if="loading">
			<div
				class="flex flex-col gap-2 border-t border-dashed border-outline-gray-3 pt-4"
			>
				<Skeleton class="h-3 w-32 rounded-4" />
				<Skeleton class="h-8 w-40 rounded-4" />
				<Skeleton class="h-3 w-28 rounded-4" />
			</div>

			<div
				v-for="rows in [3, 2]"
				:key="rows"
				class="flex flex-col gap-2 border-t border-dashed border-outline-gray-3 pt-4"
			>
				<div
					v-for="row in rows"
					:key="row"
					class="flex h-5 items-center justify-between"
				>
					<Skeleton class="h-3 w-28 rounded-4" />
					<Skeleton class="h-3 w-20 rounded-4" />
				</div>
			</div>
		</template>

		<LoadError
			v-else-if="failed"
			class="border-t border-dashed border-outline-gray-3 pt-4"
			:message="__('Couldn\'t load this month\'s bill.')"
			@retry="forecast.reload()"
		/>

		<template v-else>
			<div
				class="flex flex-col gap-1 border-t border-dashed border-outline-gray-3 pt-4"
			>
				<span class="text-sm text-ink-gray-6">
					{{ data?.tax_note ? __('Estimated bill · {0}', [data.tax_note]) : __('Estimated bill') }}
				</span>

				<span class="text-4xl-semibold tabular-nums text-ink-gray-9">
					{{ money(projected, currency) }}
				</span>

				<span class="text-sm text-ink-gray-6">
					{{ __('Invoice on {0}', [shortDate(data?.period_end)]) }}
				</span>
			</div>

			<dl
				class="flex flex-col gap-2 border-t border-dashed border-outline-gray-3 pt-4 text-sm"
			>
				<div
					v-for="line in lines"
					:key="line.label"
					class="flex justify-between gap-3"
				>
					<dt class="text-ink-gray-6">{{ line.label }}</dt>

					<dd class="text-base-semibold tabular-nums text-ink-gray-9">
						{{ money(line.value, currency) }}
					</dd>
				</div>
			</dl>

			<div
				class="mt-auto flex flex-col gap-2 border-t border-dashed border-outline-gray-3 pt-4 text-sm"
			>
				<div v-if="change" class="flex justify-between gap-3">
					<span class="text-ink-gray-6">
						{{ __('vs {0} invoice', [data?.previous_label ?? __('last')]) }}
					</span>

					<span class="text-base-semibold tabular-nums text-ink-gray-9">
						{{ change }}
					</span>
				</div>

				<button
					type="button"
					class="self-start text-base-semibold text-ink-gray-9 transition-colors hover:text-ink-gray-7"
					@click="$emit('open')"
				>
					{{ __('See breakdown') }}
					→
				</button>
			</div>
		</template>
	</section>
</template>
