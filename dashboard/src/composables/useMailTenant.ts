import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { mailTenantParams } from '@/composables/useMail'
import { submitOrThrow } from '@/lib/frappeCall'
import type { MailActivity, MailLimits, MailTenantProfile } from '@/types/mail'

export const ACTIVITY_DAYS = 30

/** True when the team selects the send limits of the tenant. Mailroom decides it for each tenant. */
export const canSetSendLimits = (limits?: MailLimits | null): boolean =>
	!!limits?.custom_send_limits && limits.send_limits.length > 0

/** One Mail Tenant as Mailroom holds it now: its limits and its usage.
 *  Call it in the setup of a component that is keyed by the tenant. */
export const useMailTenant = (tenant: string) => {
	const scope = mailTenantParams(tenant)
	type Scope = ReturnType<typeof scope>

	const profileCall = useCall<MailTenantProfile, Scope>({
		url: method(API.mailTenant),
		params: scope,
	})

	const updateCall = useCall<
		MailTenantProfile,
		Scope & { default_daily_send_limit: number }
	>({ url: method(API.updateMailTenant), method: 'POST', immediate: false })

	return {
		profile: computed(() => profileCall.data),
		profileLoading: computed(() => profileCall.loading && !profileCall.data),
		profileError: computed(() => profileCall.error),
		reloadProfile: () => profileCall.reload(),

		/** Set the daily send limit that a new account starts with. */
		setDefaultSendLimit: async (limit: number): Promise<void> => {
			await submitOrThrow(updateCall, {
				...scope(),
				default_daily_send_limit: limit,
			})
			await profileCall.reload()
		},
	}
}

/** The mail a Mail Tenant sent and received on each of the last days. */
export const useMailActivity = (tenant: string) => {
	const scope = mailTenantParams(tenant)

	const activityCall = useCall<
		MailActivity,
		ReturnType<typeof scope> & { days: number }
	>({
		url: method(API.mailActivity),
		params: () => ({ ...scope(), days: ACTIVITY_DAYS }),
	})

	return { activity: computed(() => activityCall.data) }
}
