<script setup lang="ts">
import { FormControl } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import { answerPartnerRequest } from '@/composables/usePartnerLinks'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PartnerRequest } from '@/types/api'

/** The customer's answer to one request, before it confirms. */
export interface PartnerRequestAnswer {
	request: PartnerRequest
	approve: boolean
	partnerName: string
	currency: string
}

const emit = defineEmits<{ answered: [request: PartnerRequest] }>()
const target = defineModel<PartnerRequestAnswer | null>('target', {
	default: null,
})

const amount = ref(0)
const saving = ref(false)
const error = ref('')

watch(target, (answer) => {
	amount.value = answer?.request.amount ?? 0
	error.value = ''
})

const isBudget = computed(() => target.value?.request.request_type === 'Budget')
const title = computed(() => {
	if (!target.value?.approve) return __('Decline the request')
	return isBudget.value ? __('Approve the budget') : __('Give Developer access')
})
const message = computed(() => {
	const answer = target.value
	if (!answer) return ''
	if (!answer.approve)
		return __('{0} sees that you declined.', [answer.partnerName])
	if (isBudget.value)
		return __(
			'{0} asked for {1} a month. You can approve a different amount.',
			[
				answer.partnerName,
				money(answer.request.amount, answer.currency, {
					trimTrailingZeros: true,
				}),
			],
		)
	return __('{0} can create, change and delete your servers.', [
		answer.partnerName,
	])
})

async function confirm(answer: PartnerRequestAnswer): Promise<void> {
	const approved = isBudget.value && answer.approve ? Number(amount.value) : 0
	if (isBudget.value && answer.approve && !(approved > 0)) {
		error.value = __('Enter the monthly budget to approve.')
		return
	}
	saving.value = true
	error.value = ''
	try {
		const request = await answerPartnerRequest(
			answer.request.name,
			answer.approve,
			isBudget.value && answer.approve ? approved : undefined,
		)
		target.value = null
		successToast(
			answer.approve ? __('Request approved') : __('Request declined'),
		)
		emit('answered', request)
	} catch (failure) {
		error.value = getErrorMessage(failure, "We couldn't answer the request.")
	} finally {
		saving.value = false
	}
}
</script>

<template>
	<ConfirmDialog
		v-model:target="target"
		:title="title"
		:confirm-label="target?.approve ? __('Approve') : __('Decline')"
		:theme="target?.approve ? undefined : 'red'"
		:loading="saving"
		:error="error"
		@confirm="confirm"
	>
		<p class="text-p-base text-ink-gray-7">{{ message }}</p>
		<FormControl
			v-if="target?.approve && isBudget"
			v-model="amount"
			class="mt-4"
			type="number"
			min="0"
			:label="__('Monthly budget, before tax ({0})', [target.currency])"
		/>
	</ConfirmDialog>
</template>
