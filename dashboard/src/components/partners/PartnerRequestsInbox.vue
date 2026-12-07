<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed } from 'vue'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PartnerRequest } from '@/types/api'

interface PartnerRequestsInboxProps {
	requests: PartnerRequest[]
	partnerName: string
	currency: string
	/** Only a member who manages partners answers. */
	canManage: boolean
}

const props = defineProps<PartnerRequestsInboxProps>()
const emit = defineEmits<{
	answer: [request: PartnerRequest, approve: boolean]
}>()

const openRequests = computed(() =>
	props.requests.filter((request) => request.status === 'Open'),
)

function getTitle(request: PartnerRequest): string {
	if (request.request_type === 'Developer Access')
		return __('{0} asks for Developer access', [props.partnerName])
	return __('{0} asks for a budget of {1} a month', [
		props.partnerName,
		money(request.amount, props.currency, { trimTrailingZeros: true }),
	])
}
</script>

<template>
	<section
		v-if="openRequests.length"
		class="divide-y divide-outline-amber-2 rounded-6 border border-outline-amber-2 bg-surface-amber-1"
		:aria-label="__('Requests from your partner')"
	>
		<div
			v-for="request in openRequests"
			:key="request.name"
			class="flex flex-wrap items-center gap-3 p-4"
		>
			<div class="min-w-0 flex-1">
				<p class="text-base-medium text-ink-gray-9">{{ getTitle(request) }}</p>
				<p class="mt-0.5 text-p-sm text-ink-gray-6">{{ request.reason }}</p>
				<p class="mt-1 text-xs tabular-nums text-ink-gray-5">
					{{ __('Asked {0}', [formatDate(request.requested_on)]) }}
				</p>
			</div>
			<template v-if="canManage">
				<Button
					:label="__('Decline')"
					@click="emit('answer', request, false)"
				/>
				<Button
					variant="solid"
					:label="__('Approve')"
					@click="emit('answer', request, true)"
				/>
			</template>
		</div>
	</section>
</template>
