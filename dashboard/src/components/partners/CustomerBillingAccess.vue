<script setup lang="ts">
import { Badge, Button } from 'frappe-ui'
import { computed } from 'vue'
import SpendingLimitBar from '@/components/partners/SpendingLimitBar.vue'
import { isPartnerPaying } from '@/composables/usePartnerLinks'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { CustomerSummary, PartnerRequestType } from '@/types/api'

interface CustomerBillingAccessProps {
	customer: CustomerSummary
	/** A partner manager changes the limit, asks for changes, and stops paying. */
	canManage: boolean
}

const props = defineProps<CustomerBillingAccessProps>()

const emit = defineEmits<{
	stopPaying: []
	setLimit: []
	ask: [type: PartnerRequestType]
}>()

const isPartnerPayer = computed(() => props.customer.payer === 'Partner')

const openRequest = (type: PartnerRequestType) =>
	props.customer.requests.find(
		(request) => request.request_type === type && request.status === 'Open',
	)
const openBudget = computed(() => openRequest('Budget'))
const openAccess = computed(() => openRequest('Developer Access'))

const amount = (value: number) =>
	money(value, props.customer.currency, { trimTrailingZeros: true })

const payerText = computed(() => {
	const customer = props.customer
	if (customer.payer === 'Partner Requested')
		return __('{0} asked you to pay. They pay until you accept.', [
			customer.customer_name,
		])
	if (customer.payer === 'Partner')
		return isPartnerPaying(customer)
			? __('You pay since {0}.', [formatDate(customer.partner_pays_from)])
			: __('You pay from {0}.', [formatDate(customer.partner_pays_from)])
	if (isPartnerPaying(customer))
		return __('You pay until {0}. Then {1} pays.', [
			formatDate(customer.partner_pays_until),
			customer.customer_name,
		])
	return __('{0} pays for its own usage.', [customer.customer_name])
})

const limitTitle = computed(() =>
	isPartnerPayer.value ? __('Spending limit') : __('Budget'),
)
const limitText = computed(() => {
	const customer = props.customer
	if (isPartnerPayer.value)
		return customer.spending_limit
			? __('You set it. It counts all servers in this team.')
			: __('No limit. The customer can add servers on your bill.')
	return customer.spending_limit
		? __('{0} set it. It counts the servers your team adds.', [
				customer.customer_name,
			])
		: __('No budget. Your team can add servers without a limit.')
})

const limitWarning = (left: string) =>
	isPartnerPayer.value
		? __(
				'Neither you nor {0} can add a server that costs more than {1} a month.',
				[props.customer.customer_name, left],
			)
		: __(
				'You cannot add a server that costs more than {0} a month. Ask for more budget.',
				[left],
			)

const paymentText = computed(() => {
	const payment = props.customer.payment
	if (!payment) return ''
	if (payment.health === 'No payment method') return __('No payment method')
	return payment.method_type ?? __('Payment method')
})
</script>

<template>
	<section
		class="divide-y divide-outline-gray-1 rounded-6 border border-outline-gray-2"
		:aria-label="__('Billing and access')"
	>
		<div class="flex flex-wrap items-center justify-between gap-3 p-4">
			<div class="min-w-0">
				<p class="text-base-medium text-ink-gray-8">{{ __('Who pays') }}</p>
				<p class="mt-0.5 text-p-sm text-ink-gray-5">{{ payerText }}</p>
			</div>
			<Button
				v-if="canManage && isPartnerPayer"
				:label="__('Stop paying')"
				@click="emit('stopPaying')"
			/>
		</div>

		<div
			v-if="customer.payment"
			class="flex flex-wrap items-center justify-between gap-3 p-4"
		>
			<div class="min-w-0">
				<p class="text-base-medium text-ink-gray-8">
					{{ __('Payment method') }}
				</p>
				<p class="mt-0.5 text-p-sm text-ink-gray-5">{{ paymentText }}</p>
			</div>
			<Badge
				variant="subtle"
				:theme="customer.payment.health === 'OK' ? 'green' : 'amber'"
				:label="
					customer.payment.health === 'OK' ? __('OK') : __('Needs attention')
				"
			/>
		</div>

		<div class="flex flex-col gap-3 p-4">
			<div class="flex flex-wrap items-center justify-between gap-3">
				<div class="min-w-0">
					<p class="text-base-medium text-ink-gray-8">{{ limitTitle }}</p>
					<p class="mt-0.5 text-p-sm text-ink-gray-5">{{ limitText }}</p>
				</div>
				<Button
					v-if="canManage && isPartnerPayer"
					:label="customer.spending_limit ? __('Change') : __('Set limit')"
					@click="emit('setLimit')"
				/>
				<Badge
					v-else-if="openBudget"
					variant="subtle"
					theme="amber"
					:label="__('Asked for {0}', [amount(openBudget.amount)])"
				/>
				<Button
					v-else-if="canManage"
					:label="customer.spending_limit ? __('Ask for more') : __('Ask for a budget')"
					@click="emit('ask', 'Budget')"
				/>
			</div>
			<SpendingLimitBar
				:used="customer.spending_limit_used"
				:limit="customer.spending_limit"
				:currency="customer.currency"
				:used-label="
					isPartnerPayer ? __('a month in use') : __('a month on servers you added')
				"
				:warning="limitWarning"
			/>
		</div>

		<div class="flex flex-wrap items-center justify-between gap-3 p-4">
			<div class="min-w-0">
				<p class="text-base-medium text-ink-gray-8">{{ __('Access') }}</p>
				<p class="mt-0.5 text-p-sm text-ink-gray-5">
					{{ customer.role === 'Developer'
							? __('Your team can create, change and delete servers.')
							: __('Your team can see servers and sites, and cannot change them.') }}
				</p>
			</div>
			<Badge
				v-if="openAccess"
				variant="subtle"
				theme="amber"
				:label="__('Request sent')"
			/>
			<Button
				v-else-if="canManage && customer.role === 'Viewer'"
				:label="__('Ask for Developer access')"
				@click="emit('ask', 'Developer Access')"
			/>
			<Badge v-else variant="subtle" theme="gray" :label="customer.role" />
		</div>
	</section>
</template>
