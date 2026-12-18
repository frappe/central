import { computed, ref, watch } from 'vue'
import { useCreditTransfers } from '@/composables/useCreditTransfers'
import { getErrorMessage } from '@/lib/feedback'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

/** The transfer credit form: its fields, the limits it checks and its submit. */
export function useTransferCreditForm() {
	const { transfers, requestCall, request } = useCreditTransfers()

	const toTeam = ref('')
	const amount = ref<number>()
	const reason = ref('')
	const formError = ref('')
	watch([toTeam, amount, reason], () => (formError.value = ''))

	const transferable = computed(() => Number(transfers.data?.transferable ?? 0))
	const currency = computed(() => transfers.data?.currency)
	const value = computed(() => Number(amount.value) || 0)
	const needsApproval = computed(
		() =>
			value.value > 0 &&
			value.value >= Number(transfers.data?.approval_limit ?? 0),
	)
	const canSubmit = computed(
		() =>
			toTeam.value.trim().length > 0 &&
			reason.value.trim().length > 0 &&
			value.value > 0 &&
			value.value <= transferable.value,
	)
	const submitLabel = computed(() =>
		value.value > 0
			? __('Transfer {0}', [money(value.value, currency.value)])
			: __('Transfer'),
	)

	function reset(): void {
		toTeam.value = ''
		amount.value = undefined
		reason.value = ''
		formError.value = ''
		transfers.reload()
	}

	async function submit(): Promise<boolean> {
		if (!canSubmit.value) return false
		try {
			await request(toTeam.value.trim(), value.value, reason.value.trim())
			return true
		} catch (error) {
			formError.value = getErrorMessage(
				error,
				__("The transfer couldn't be requested."),
			)
			return false
		}
	}

	return {
		toTeam,
		amount,
		reason,
		formError,
		transferable,
		currency,
		needsApproval,
		canSubmit,
		submitLabel,
		submitting: computed(() => requestCall.loading),
		reset,
		submit,
	}
}
