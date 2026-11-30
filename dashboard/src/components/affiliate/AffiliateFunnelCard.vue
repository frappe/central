<script setup lang="ts">
import { Tooltip } from 'frappe-ui'
import { computed } from 'vue'
import BillingCard from '@/components/billing/BillingCard.vue'
import { __ } from '@/lib/translate'
import type { AffiliateFunnel } from '@/types/affiliates'

interface AffiliateFunnelCardProps {
	funnel: AffiliateFunnel
}

const props = defineProps<AffiliateFunnelCardProps>()

const steps = computed(() => {
	const funnel = props.funnel
	const counts = [
		{ label: __('Signed up'), count: funnel.signed_up },
		{ label: __('Started a site'), count: funnel.started_site },
		{ label: __('Added a card'), count: funnel.added_card },
		{ label: __('Paying'), count: funnel.paying },
	]
	// Every step is a share of the signups, so the bar and its percent always agree.
	return counts.map((step) => {
		const width = funnel.signed_up ? (step.count / funnel.signed_up) * 100 : 0
		return {
			...step,
			width,
			share: Math.round(width),
			people: __('{0} of {1} people', [step.count, funnel.signed_up]),
		}
	})
})

// Every paying team also has a card.
const waitingToPay = computed(
	() => props.funnel.added_card - props.funnel.paying,
)
</script>

<template>
	<BillingCard :title="__('Where people stop')">
		<div class="space-y-3">
			<div
				v-for="step in steps"
				:key="step.label"
				class="grid grid-cols-[8rem_1fr_5.5rem] items-center gap-4 sm:grid-cols-[11rem_1fr_6rem]"
			>
				<span class="text-base text-ink-gray-8">{{ step.label }}</span>
				<Tooltip :text="step.people">
					<div
						class="h-6 overflow-hidden rounded-4 bg-surface-gray-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-outline-gray-3"
						tabindex="0"
						:aria-label="`${step.label}: ${step.people}`"
					>
						<div
							class="h-full rounded-4 bg-surface-gray-4"
							:style="{ width: `${step.width}%` }"
						/>
					</div>
				</Tooltip>
				<span class="text-end text-base tabular-nums text-ink-gray-8">
					{{ step.share }}%
				</span>
			</div>
		</div>
		<p
			v-if="waitingToPay"
			class="mt-4 flex items-center gap-2 text-p-sm text-ink-gray-6"
		>
			<span class="lucide-hourglass size-3.5" aria-hidden="true" />
			{{ __('{0} added a card and haven\'t paid yet.', [
					waitingToPay,
				]) }}
		</p>
	</BillingCard>
</template>
