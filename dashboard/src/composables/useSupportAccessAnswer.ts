import { ref } from 'vue'
import {
	type SupportAccess,
	useSupportAccess,
} from '@/composables/useSupportAccess'
import { getErrorMessage, reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'

export type ConfirmedAnswer = 'accept' | 'revoke'

/** Allow, decline or end one support access, with the state a confirm dialog needs. */
export function useSupportAccessAnswer() {
	const { answer } = useSupportAccess()

	const target = ref<SupportAccess | null>(null)
	// Kept apart from `target` so the dialog copy does not change while it closes.
	const kind = ref<ConfirmedAnswer>('revoke')
	const targetLabel = ref('')
	const confirming = ref(false)
	const confirmError = ref('')
	const declining = ref('')

	function ask(
		access: SupportAccess,
		confirmed: ConfirmedAnswer,
		label: string,
	): void {
		kind.value = confirmed
		targetLabel.value = label
		target.value = access
	}

	async function confirm(done: string): Promise<void> {
		if (!target.value) return
		confirming.value = true
		confirmError.value = ''
		try {
			await answer(target.value.name, kind.value)
			target.value = null
			successToast(done)
		} catch (failure) {
			confirmError.value = getErrorMessage(
				failure,
				"Support access couldn't be changed.",
			)
		} finally {
			confirming.value = false
		}
	}

	async function decline(access: SupportAccess): Promise<void> {
		declining.value = access.name
		try {
			await answer(access.name, 'reject')
			successToast(__('Support request declined'))
		} catch (failure) {
			reportError(failure, { title: __("The request couldn't be declined") })
		} finally {
			declining.value = ''
		}
	}

	return {
		target,
		kind,
		targetLabel,
		confirming,
		confirmError,
		declining,
		ask,
		confirm,
		decline,
	}
}
