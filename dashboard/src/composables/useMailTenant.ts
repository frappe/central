import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { mailTenantParams } from '@/composables/useMail'
import type { MailActivity, MailTenantProfile } from '@/types/mail'

export const ACTIVITY_DAYS = 30

/** One Mail Tenant as Mailroom holds it now: its limits, its usage and its mail per day.
 *  Call it in the setup of a component that is keyed by the tenant. */
export const useMailTenant = (tenant: string) => {
	const scope = mailTenantParams(tenant)

	const profileCall = useCall<MailTenantProfile, ReturnType<typeof scope>>({
		url: method(API.mailTenant),
		params: scope,
	})

	const activityCall = useCall<
		MailActivity,
		ReturnType<typeof scope> & { days: number }
	>({
		url: method(API.mailActivity),
		params: () => ({ ...scope(), days: ACTIVITY_DAYS }),
	})

	return {
		profile: computed(() => profileCall.data),
		profileLoading: computed(() => profileCall.loading && !profileCall.data),
		profileError: computed(() => profileCall.error),
		reloadProfile: () => profileCall.reload(),
		activity: computed(() => activityCall.data),
	}
}
