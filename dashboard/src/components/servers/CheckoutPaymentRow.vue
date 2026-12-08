<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed } from 'vue'
import { __ } from '@/lib/translate'

interface CheckoutPaymentRowProps {
	/** True after a Create server click that stopped for a missing payment method. */
	isHighlighted: boolean
	/** True once the user adds a payment method on this page. */
	hasJustAdded: boolean
	/** "₹800 credit, valid for 60 days", or null when there is none to get. */
	welcomeCredit: string | null
}

const props = defineProps<CheckoutPaymentRowProps>()
const emit = defineEmits<{ add: [] }>()

const description = computed(() => {
	if (props.isHighlighted)
		return __('Add a payment method to create this server.')
	if (props.welcomeCredit)
		return __('Add one to get {0}.', [props.welcomeCredit])
	return __('Servers are billed monthly to your payment method.')
})
</script>

<template>
	<div
		v-if="hasJustAdded"
		class="flex items-center gap-2 rounded-6 border border-outline-gray-2 px-4 py-3 text-base text-ink-gray-7"
		role="status"
	>
		<span
			class="lucide-circle-check size-4 text-ink-green-6"
			aria-hidden="true"
		/>
		{{ __('Payment method added') }}
	</div>
	<div
		v-else
		class="flex items-center justify-between gap-4 rounded-6 border px-4 py-3 transition-colors duration-200"
		:class="
			isHighlighted
				? 'border-outline-amber-2 bg-surface-amber-1'
				: 'border-outline-gray-2'
		"
	>
		<div class="flex min-w-0 items-start gap-3">
			<span
				class="lucide-credit-card mt-0.5 size-4 shrink-0"
				:class="isHighlighted ? 'text-ink-amber-7' : 'text-ink-gray-5'"
				aria-hidden="true"
			/>
			<div class="min-w-0 space-y-0.5">
				<p class="text-base-medium text-ink-gray-8">
					{{ __('No payment method') }}
				</p>
				<p
					class="text-p-sm"
					:class="isHighlighted ? 'text-ink-amber-7' : 'text-ink-gray-5'"
					aria-live="polite"
				>
					{{ description }}
				</p>
			</div>
		</div>
		<Button
			class="shrink-0"
			:variant="isHighlighted ? 'solid' : 'subtle'"
			:label="__('Add')"
			@click="emit('add')"
		/>
	</div>
</template>
