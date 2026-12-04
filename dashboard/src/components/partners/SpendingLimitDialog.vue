<script setup lang="ts">
import { Button, FormControl } from 'frappe-ui'
import { ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import {
	type LimitOwner,
	setPartnerSpendingLimit,
} from '@/composables/usePartnerLinks'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PartnerLink } from '@/types/api'

/** The link whose limit changes, and the words that fit the side that sets it. */
export interface SpendingLimitChange {
	link: string
	owner: LimitOwner
	limit: number
	currency: string
	title: string
	message: string
}

const emit = defineEmits<{ changed: [link: PartnerLink] }>()
const target = defineModel<SpendingLimitChange | null>('target', {
	default: null,
})

const amount = ref(0)
const saving = ref(false)
const error = ref('')

watch(target, (change) => {
	amount.value = change?.limit ?? 0
	error.value = ''
})

// Only Remove limit removes it, so an empty field cannot remove it by mistake.
function saveAmount(change: SpendingLimitChange): void {
	const limit = Number(amount.value)
	if (!(limit > 0)) {
		error.value = __('Enter a monthly amount above 0.')
		return
	}
	save(change, limit)
}

function getSavedMessage(
	owner: LimitOwner,
	limit: number,
	currency: string,
): string {
	if (owner === 'Customer') {
		return limit
			? __('Budget set to {0}', [money(limit, currency)])
			: __('Budget removed')
	}
	return limit
		? __('Spending limit set to {0}', [money(limit, currency)])
		: __('Spending limit removed')
}

async function save(change: SpendingLimitChange, limit: number): Promise<void> {
	saving.value = true
	error.value = ''
	try {
		const link = await setPartnerSpendingLimit(change.link, change.owner, limit)
		target.value = null
		successToast(getSavedMessage(change.owner, limit, change.currency))
		emit('changed', link)
	} catch (failure) {
		error.value = getErrorMessage(failure, "We couldn't save the limit.")
	} finally {
		saving.value = false
	}
}
</script>

<template>
	<ConfirmDialog
		v-model:target="target"
		:title="target?.title ?? ''"
		:confirm-label="__('Save limit')"
		:loading="saving"
		:error="error"
		@confirm="saveAmount"
	>
		<p class="text-p-base text-ink-gray-7">{{ target?.message }}</p>
		<FormControl
			v-model="amount"
			class="mt-4"
			type="number"
			:label="__('Monthly limit, before tax ({0})', [target?.currency ?? ''])"
			min="0"
		/>
		<template v-if="target?.limit" #secondaryAction>
			<Button
				variant="subtle"
				theme="red"
				:label="__('Remove limit')"
				:disabled="saving"
				@click="target && save(target, 0)"
			/>
		</template>
	</ConfirmDialog>
</template>
