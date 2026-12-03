<script setup lang="ts">
import { Alert } from 'frappe-ui'
import { computed, ref } from 'vue'
import AddMethodDialog from '@/components/AddMethodDialog.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useCapabilities } from '@/composables/useCapabilities'
import { __ } from '@/lib/translate'

// Shown while the team still has a card saved on Stripe in INR (ADR 0029). The card
// keeps working; once a card or UPI is added on Razorpay, the server detaches it.
const { methods, reloadMethods } = useBillingOverview()
const { canManageBilling } = useCapabilities()
const showAdd = ref(false)

const show = computed(() =>
	(methods.data ?? []).some((method) => method.needs_replacing),
)
</script>

<template>
	<Alert
		v-if="show"
		theme="amber"
		:title="__('Add your card or UPI again')"
		:description="
			canManageBilling
				? __(
						'We now charge Indian cards and UPI through Razorpay. Your current card keeps working until you add one, and is then removed.',
					)
				: __(
						'We now charge Indian cards and UPI through Razorpay. Ask a team admin to add a card or UPI again.',
					)
		"
		:primary-action="
			canManageBilling
				? { label: __('Add card or UPI'), onClick: () => (showAdd = true) }
				: undefined
		"
	/>
	<AddMethodDialog v-model="showAdd" @done="reloadMethods" />
</template>
