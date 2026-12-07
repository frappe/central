<script setup lang="ts">
import { FormControl, Textarea } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import { requestPartnerChange } from '@/composables/usePartnerLinks'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { PartnerRequest, PartnerRequestType } from '@/types/api'

/** What the partner asks its customer for. */
export interface PartnerRequestDraft {
	link: string
	type: PartnerRequestType
	customerName: string
	currency: string
	/** For a budget: the current limit, to start the amount from. */
	currentLimit: number
}

const emit = defineEmits<{ sent: [request: PartnerRequest] }>()
const target = defineModel<PartnerRequestDraft | null>('target', {
	default: null,
})

const reason = ref('')
const amount = ref(0)
const sending = ref(false)
const error = ref('')

watch(target, (draft) => {
	reason.value = ''
	amount.value = draft?.currentLimit ?? 0
	error.value = ''
})

const isBudget = computed(() => target.value?.type === 'Budget')
const title = computed(() =>
	isBudget.value ? __('Ask for a budget') : __('Ask for Developer access'),
)
const message = computed(() => {
	const name = target.value?.customerName ?? ''
	return isBudget.value
		? __(
				'{0} sets the most your team may add to its monthly bill. They can approve a different amount.',
				[name],
			)
		: __(
				'With Developer access your team can create, change and delete servers for {0}.',
				[name],
			)
})

async function send(draft: PartnerRequestDraft): Promise<void> {
	if (!reason.value.trim()) {
		error.value = __('Enter why you need it.')
		return
	}
	if (isBudget.value && !(Number(amount.value) > 0)) {
		error.value = __('Enter the monthly amount you need.')
		return
	}
	sending.value = true
	error.value = ''
	try {
		const request = await requestPartnerChange(
			draft.link,
			draft.type,
			reason.value.trim(),
			isBudget.value ? Number(amount.value) : 0,
		)
		target.value = null
		successToast(__('Request sent to {0}', [draft.customerName]))
		emit('sent', request)
	} catch (failure) {
		error.value = getErrorMessage(failure, "We couldn't send the request.")
	} finally {
		sending.value = false
	}
}
</script>

<template>
	<ConfirmDialog
		v-model:target="target"
		:title="title"
		:confirm-label="__('Send request')"
		:loading="sending"
		:error="error"
		@confirm="send"
	>
		<p class="text-p-base text-ink-gray-7">{{ message }}</p>
		<div class="mt-4 flex flex-col gap-4">
			<FormControl
				v-if="isBudget"
				v-model="amount"
				type="number"
				min="0"
				:label="__('Monthly budget, before tax ({0})', [target?.currency ?? ''])"
			/>
			<Textarea
				v-model="reason"
				:label="__('Why you need it')"
				:placeholder="__('The customer reads this before they answer.')"
				:rows="3"
				:maxlength="500"
			/>
		</div>
	</ConfirmDialog>
</template>
