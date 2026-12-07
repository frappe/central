<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed } from 'vue'
import { nextPayerChangeDay } from '@/composables/usePartnerLinks'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { CustomerSummary } from '@/types/api'

interface CustomerAttentionBannerProps {
	customer: CustomerSummary
	/** Only a partner manager answers a pay request. */
	canManage: boolean
}

const props = defineProps<CustomerAttentionBannerProps>()
const emit = defineEmits<{ accept: []; decline: [] }>()

const openMail = (email: string) => window.open(`mailto:${email}`)

// A pay request waits on the partner, so it comes before a payment problem.
const notice = computed(() => {
	const customer = props.customer
	if (customer.payer === 'Partner Requested')
		return {
			kind: 'pay-request' as const,
			title: __('{0} asked you to pay for its usage', [customer.customer_name]),
			text: __('If you accept, you pay from {0}.', [
				formatDate(nextPayerChangeDay()),
			]),
		}
	if (customer.payment && customer.payment.health !== 'OK')
		return {
			kind: 'payment' as const,
			title:
				customer.payment.health === 'No payment method'
					? __('{0} has no payment method', [customer.customer_name])
					: __("{0}'s payment needs attention", [customer.customer_name]),
			text: __('Their servers may stop if the next invoice is not paid.'),
		}
	return null
})
</script>

<template>
	<div
		v-if="notice"
		role="status"
		class="flex flex-wrap items-center gap-3 rounded-6 border border-outline-amber-2 bg-surface-amber-1 p-4"
	>
		<div class="min-w-0 flex-1">
			<p class="text-base-medium text-ink-gray-9">{{ notice.title }}</p>
			<p class="mt-0.5 text-p-sm text-ink-gray-6">{{ notice.text }}</p>
		</div>
		<template v-if="notice.kind === 'pay-request' && canManage">
			<Button :label="__('Decline')" @click="emit('decline')" />
			<Button variant="solid" :label="__('Accept')" @click="emit('accept')" />
		</template>
		<Button
			v-else-if="notice.kind === 'payment'"
			icon-left="lucide-mail"
			:label="__('Email owner')"
			@click="openMail(customer.customer_email)"
		/>
	</div>
</template>
