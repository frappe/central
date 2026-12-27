import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { useAI } from '@/composables/useAI'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { useSession } from '@/composables/useSession'
import { submitOrThrow } from '@/lib/frappeCall'
import { __ } from '@/lib/translate'

export const KEY_CAP_ALERT_MAXIMUM = 95

export function parseKeyCapAlert(value: string): number | null {
	const trimmed = String(value).trim()
	if (!/^\d+$/.test(trimmed)) return null
	const percent = Number(trimmed)
	return percent <= KEY_CAP_ALERT_MAXIMUM ? percent : null
}

const saveCall = useCall<
	{ key_cap_alert_percent: number },
	{ team: string; percent: number }
>({
	url: method(API.setAIKeyCapAlert),
	method: 'POST',
	immediate: false,
})

export function useKeyCapAlert() {
	const { ai, reloadAI } = useAI()
	const { activeTeam } = useSession()
	const failure = useLatestFailure(__("Couldn't save the usage alert."))

	async function save(percent: number): Promise<boolean> {
		return failure.run(async () => {
			await submitOrThrow(saveCall, { team: activeTeam.value!, percent })
			await reloadAI()
		})
	}

	return {
		percent: computed(() => ai.value?.key_cap_alert_percent ?? 85),
		saving: computed(() => saveCall.loading),
		error: failure.message,
		clearError: failure.clear,
		save,
	}
}
