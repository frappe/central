<script setup lang="ts">
import { ErrorMessage, TextInput } from 'frappe-ui'
import { computed, watch } from 'vue'
import { currencySymbol, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { Currency } from '@/types/billing'

interface UpiLimitFieldProps {
	/** The most a new mandate can have. */
	max: number
	/** The team's last invoice total, to warn when the limit is below it. */
	lastInvoice: number
	currency: Currency
}

const props = defineProps<UpiLimitFieldProps>()
// What the customer typed. It starts at the most a mandate can have,
// and some banks and UPI apps allow less for Autopay.
const limit = defineModel<number | string>()
// The entered limit when it is valid, or null.
const validLimit = defineModel<number | null>('valid', { default: null })

// The entered limit as a number, or null while the field is empty or not a number.
const amount = computed<number | null>(() => {
	if (limit.value === undefined || limit.value === '') return null
	const value = Number(limit.value)
	return Number.isNaN(value) ? null : value
})

const isValid = computed(() => {
	const value = amount.value
	return (
		value !== null &&
		Number.isInteger(value) &&
		value >= 1 &&
		value <= props.max
	)
})

watch(
	() => (isValid.value ? amount.value : null),
	(value) => {
		validLimit.value = value
	},
	{ immediate: true },
)

function rupees(value: number): string {
	return money(value, props.currency, { trimTrailingZeros: true })
}

const error = computed(() =>
	isValid.value
		? ''
		: __('Enter an amount from {0} to {1}.', [rupees(1), rupees(props.max)]),
)

const warning = computed(() => {
	const value = amount.value
	if (!isValid.value || value === null || value >= props.lastInvoice) return ''
	return __(
		'Your last invoice was {0}. An invoice above {1} is paid from credits or another payment method.',
		[rupees(props.lastInvoice), rupees(value)],
	)
})
</script>

<template>
	<div class="rounded-6 border border-outline-gray-2 px-4 py-3">
		<TextInput
			v-model="limit"
			type="number"
			step="1"
			min="1"
			:max="max"
			:label="__('Mandate limit')"
			:description="__('The most we debit at one time, up to {0}. Set a lower limit if your bank or UPI app allows less for Autopay.', [rupees(max)])"
		>
			<template #prefix>
				<span class="text-sm text-ink-gray-5"
					>{{ currencySymbol(currency) }}</span
				>
			</template>
		</TextInput>
		<ErrorMessage v-if="error" class="mt-1.5" :message="error" />
		<p v-else-if="warning" class="mt-1.5 text-p-sm text-ink-amber-6">
			{{ warning }}
		</p>
	</div>
</template>
