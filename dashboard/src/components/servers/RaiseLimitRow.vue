<script setup lang="ts">
import { computed } from 'vue'
import SeeTiersButton from '@/components/servers/SeeTiersButton.vue'
import { useSpendingLimits } from '@/composables/useSpendingLimits'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

interface Props {
	tier: string
}

const props = defineProps<Props>()

const { levels, requirementsFor, currency } = useSpendingLimits()
const level = computed(() =>
	levels.value.find(({ tier }) => tier === props.tier),
)
const limit = computed(() =>
	money(Number(level.value?.max_spend ?? 0), currency.value, {
		trimTrailingZeros: true,
	}),
)
const progress = computed(() => {
	if (!level.value) return ''
	const remaining = requirementsFor(level.value)
		.filter(({ met }) => !met)
		.map(({ text, have }) => (have ? __('{0} of {1}', [have, text]) : text))
	return [__('{0} tier', [props.tier]), ...remaining].join(' · ')
})
</script>

<template>
	<div
		v-if="level"
		class="flex items-center justify-between gap-4 rounded-6 border border-outline-gray-2 px-4 py-3"
	>
		<div class="flex min-w-0 items-start gap-3">
			<span
				class="lucide-trending-up mt-0.5 size-4 shrink-0 text-ink-gray-5"
				aria-hidden="true"
			/>
			<div class="min-w-0 space-y-0.5">
				<p class="text-base-medium text-ink-gray-8">
					{{ __('Raise your limit to {0}/mo', [limit]) }}
				</p>
				<p class="text-p-sm text-ink-gray-5">{{ progress }}</p>
			</div>
		</div>
		<SeeTiersButton class="shrink-0" />
	</div>
</template>
