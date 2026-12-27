import { computed, ref } from 'vue'
import { useCreditTransfers } from '@/composables/useCreditTransfers'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { CreditTransferRow } from '@/types/billing'

/** Putting a pending transfer on hold: the chosen row, the reason and the submit. */
export function useCreditTransferHold() {
	const { objectCall, object } = useCreditTransfers()

	const holding = ref<CreditTransferRow | null>(null)
	const reason = ref('')
	const holdError = ref('')
	const isOpen = computed({
		get: () => !!holding.value,
		set: (value: boolean) => {
			if (!value) holding.value = null
		},
	})

	function start(row: CreditTransferRow): void {
		holding.value = row
		reason.value = ''
		holdError.value = ''
	}

	async function submit(): Promise<void> {
		if (!holding.value || !reason.value.trim()) return
		try {
			await object(holding.value.name, reason.value.trim())
			holding.value = null
		} catch (error) {
			holdError.value = getErrorMessage(
				error,
				__("The objection couldn't be saved."),
			)
		}
	}

	return {
		holding,
		reason,
		holdError,
		isOpen,
		saving: computed(() => objectCall.loading),
		start,
		submit,
	}
}
