<script setup lang="ts">
// App-wide billing banner, above every page: an overdue invoice, or an invoice held
// until the team adds billing details. Billing Overview shows its own alerts for both,
// so the banner stays off that page. Backend feed: get_billing_standing.
import { Button } from 'frappe-ui'
import { computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useBillingStanding } from '@/composables/useBillingStanding'
import { useCapabilities } from '@/composables/useCapabilities'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { InvoiceGroup } from '@/types/billing'

const route = useRoute()
const router = useRouter()
const { overdue, held, hasNotice, reload } = useBillingStanding()
const { canManageBilling } = useCapabilities()
const { setupDialogOpen } = useBillingSetup()

const isShown = computed(() => hasNotice.value && route.name !== 'Billing')

// A payment or saved details elsewhere clears the banner on the next page the user opens.
watch(
	() => route.name,
	() => {
		if (hasNotice.value) void reload()
	},
)

function amountOf(group: InvoiceGroup): string | null {
	return group.amount === null
		? null
		: money(group.amount, group.currency ?? 'INR')
}

function isPast(date: string): boolean {
	return date <= new Date().toISOString().slice(0, 10)
}

const overdueMessage = computed(() => {
	const group = overdue.value!
	const amount = amountOf(group)
	if (!amount)
		return __(
			'Your team has an overdue invoice. Until it is paid, no one can add servers or services. Ask a team admin to pay it.',
		)
	if (group.suspends_on && isPast(group.suspends_on))
		return __(
			'{0} is overdue, so your servers are stopped. Pay it to start them again.',
			[amount],
		)
	if (group.suspends_on)
		return __(
			'{0} is overdue. Your servers stop on {1}. Until it is paid, your team cannot add servers or services.',
			[amount, formatDate(group.suspends_on)],
		)
	return __(
		'{0} is overdue. Until it is paid, your team cannot add servers or services.',
		[amount],
	)
})

const heldMessage = computed(() => {
	const amount = amountOf(held.value!)
	if (!amount)
		return __(
			'Your team needs billing details before its invoice can be issued. Ask a team admin to add them.',
		)
	return __('Add your billing details so we can issue your invoice of {0}.', [
		amount,
	])
})

const notice = computed(() =>
	overdue.value
		? {
				isUrgent: true,
				message: overdueMessage.value,
				action: canManageBilling.value
					? {
							label: __('Pay now'),
							onClick: () => router.push({ name: 'BillingInvoices' }),
						}
					: null,
			}
		: {
				isUrgent: false,
				message: heldMessage.value,
				action: canManageBilling.value
					? { label: __('Add billing details'), onClick: openBillingDetails }
					: null,
			},
)

async function openBillingDetails(): Promise<void> {
	await router.push({ name: 'Billing' })
	setupDialogOpen.value = true
}
</script>

<template>
	<div
		v-if="isShown"
		role="alert"
		class="flex shrink-0 items-center justify-between gap-3 border-b px-4 py-1.5"
		:class="
			notice.isUrgent
				? 'border-outline-red-2 bg-surface-red-2'
				: 'border-outline-amber-2 bg-surface-amber-2'
		"
	>
		<p
			class="min-w-0 text-p-sm"
			:class="notice.isUrgent ? 'text-ink-red-8' : 'text-ink-amber-8'"
		>
			{{ notice.message }}
		</p>
		<Button
			v-if="notice.action"
			size="sm"
			:label="notice.action.label"
			@click="notice.action.onClick"
		/>
	</div>
</template>
