import { useCall } from 'frappe-ui'
import { computed, ref } from 'vue'
import { API, method } from '@/api/methods'
import { useAI } from '@/composables/useAI'
import { useSession } from '@/composables/useSession'
import { getErrorMessage } from '@/lib/feedback'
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
	const error = ref('')

	async function save(allowedIps: AIAllowedIp[]): Promise<boolean> {
		error.value = ''
		try {
			await submitOrThrow(saveCall, {
				team: activeTeam.value!,
				allowed_ips: allowedIps,
			})
			await reloadAI()
			return true
		} catch (failure) {
			error.value = getErrorMessage(
				failure,
				__("Couldn't save the allowed IPs."),
			)
			return false
		}
	}

	return {
		allowedIps: computed(() => ai.value?.spend?.allowed_ips ?? []),
		saving: computed(() => saveCall.loading),
		error,
		save,
	}
}
