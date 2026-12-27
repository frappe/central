import { computed, ref } from 'vue'
import { useCreditTransfers } from '@/composables/useCreditTransfers'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

/** The transfer credit form: its fields, the limits it checks and its submit. */
export function useTransferCreditForm() {
	const { transfers, requestCall, request } = useCreditTransfers()

	const toTeam = ref('')
	const amount = ref<number>()
	const reason = ref('')
	const failure = useLatestFailure(__("The transfer couldn't be requested."), [
		toTeam,
		amount,
		reason,
	])

	const transferable = computed(() => Number(transfers.data?.transferable ?? 0))
	const neededByServers = computed(() =>
		Number(transfers.data?.needed_by_servers ?? 0),
	)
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
		failure.clear()
		transfers.reload()
	}

	async function submit(): Promise<boolean> {
		if (!canSubmit.value) return false
		return failure.run(() =>
			request(toTeam.value.trim(), value.value, reason.value.trim()),
		)
	}

	return {
		toTeam,
		amount,
		reason,
		formError: failure.message,
		transferable,
		neededByServers,
		currency,
		needsApproval,
		canSubmit,
		submitLabel,
		submitting: computed(() => requestCall.loading),
		reset,
		submit,
	}
}
