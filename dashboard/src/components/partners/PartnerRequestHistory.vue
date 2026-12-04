<script setup lang="ts">
import { Badge } from 'frappe-ui'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PartnerRequest } from '@/types/api'

interface PartnerRequestHistoryProps {
	requests: PartnerRequest[]
	currency: string
}

defineProps<PartnerRequestHistoryProps>()

const STATUS_THEMES: Record<
	PartnerRequest['status'],
	'amber' | 'green' | 'red' | 'gray'
> = {
	Open: 'amber',
	Approved: 'green',
	Declined: 'red',
	Withdrawn: 'gray',
}

function getTitle(request: PartnerRequest, currency: string): string {
	if (request.request_type === 'Developer Access') return __('Developer access')
	const asked = money(request.amount, currency, { trimTrailingZeros: true })
	if (
		request.status === 'Approved' &&
		request.approved_amount !== request.amount
	)
		return __('Budget of {0}, approved at {1}', [
			asked,
			money(request.approved_amount, currency, { trimTrailingZeros: true }),
		])
	return __('Budget of {0}', [asked])
}
</script>

<template>
	<section
		v-if="requests.length"
		class="rounded-6 border border-outline-gray-2 p-4"
	>
		<h2 class="text-base-medium text-ink-gray-8">{{ __('Requests') }}</h2>
		<ul class="mt-2 divide-y divide-outline-gray-1">
			<li
				v-for="request in requests"
				:key="request.name"
				class="flex items-start gap-3 py-3"
			>
				<div class="min-w-0 flex-1">
					<p class="text-sm-medium text-ink-gray-9">
						{{ getTitle(request, currency) }}
					</p>
					<p class="mt-1 text-p-sm text-ink-gray-5">{{ request.reason }}</p>
					<p class="mt-1 text-xs tabular-nums text-ink-gray-5">
						{{ request.answered_on
								? __('Asked {0}, answered {1}', [
										formatDate(request.requested_on),
										formatDate(request.answered_on),
									])
								: __('Asked {0}', [formatDate(request.requested_on)]) }}
					</p>
				</div>
				<Badge
					variant="subtle"
					:theme="STATUS_THEMES[request.status]"
					:label="request.status"
				/>
			</li>
		</ul>
	</section>
</template>
