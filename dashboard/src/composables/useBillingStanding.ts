import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'
import type { BillingStanding } from '@/types/billing'

// One read for the whole app: the banner sits in the shell, above every page.
const standingCall = useCall<BillingStanding, { team: string }>({
	url: method(API.billingStanding),
	params: teamParams,
	immediate: false,
	refetch: true,
})

whenTeamReady(() => standingCall.reload())

export function useBillingStanding() {
	const standing = computed(() => standingCall.data ?? null)
	return {
		overdue: computed(() => standing.value?.overdue ?? null),
		held: computed(() => standing.value?.held ?? null),
		hasNotice: computed(
			() => !!(standing.value?.overdue || standing.value?.held),
		),
		reload: () => standingCall.reload(),
	}
}
