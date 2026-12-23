import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { useAI } from '@/composables/useAI'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { useSession } from '@/composables/useSession'
import { getCidrError } from '@/lib/firewall'
import { submitOrThrow } from '@/lib/frappeCall'
import { __ } from '@/lib/translate'
import type { AIAllowedIp } from '@/types/ai'

/** Check an entry before saving it; Grove validates the complete list again. */
export function getAllowedIpError(value: string): string {
	return value.includes(':')
		? __('Enter an IPv4 address or range. IPv6 is not supported.')
		: getCidrError(value)
}

const saveCall = useCall<
	{ allowed_ips: AIAllowedIp[] },
	{ team: string; allowed_ips: AIAllowedIp[] }
>({
	url: method(API.setAIAllowedIps),
	method: 'POST',
	immediate: false,
})

export function useAllowedIps() {
	const { ai, reloadAI } = useAI()
	const { activeTeam } = useSession()
	const failure = useLatestFailure(__("Couldn't save the allowed IPs."))

	async function save(allowedIps: AIAllowedIp[]): Promise<boolean> {
		return failure.run(async () => {
			await submitOrThrow(saveCall, {
				team: activeTeam.value!,
				allowed_ips: allowedIps,
			})
			await reloadAI()
		})
	}

	return {
		allowedIps: computed(() => ai.value?.spend?.allowed_ips ?? []),
		saving: computed(() => saveCall.loading),
		error: failure.message,
		clearError: failure.clear,
		save,
	}
}
