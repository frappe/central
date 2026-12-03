import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { mailTenantParams } from '@/composables/useMail'
import { submitOrThrow } from '@/lib/frappeCall'
import type { MailActivity, MailLimits, MailTenantProfile } from '@/types/mail'

export const ACTIVITY_DAYS = 30

/** What a new account of a Mail Tenant starts with. A storage limit of 0 is none. */
export interface MailTenantChanges {
	default_daily_send_limit?: number
	default_disk_quota_gb?: number
}

/** The storage, in GB, that an account can still get. Null when the tenant shares out no storage. */
export const freeDiskGb = (
	profile?: MailTenantProfile | null,
): number | null => {
	const total = profile?.limits.max_disk_gb
	if (!total) return null

	return Math.max(total - (profile.usage.allocated_disk_gb ?? 0), 0)
}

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

	const updateCall = useCall<MailTenantProfile, Scope & MailTenantChanges>({
		url: method(API.updateMailTenant),
		method: 'POST',
		immediate: false,
	})

	return {
		profile: computed(() => profileCall.data),
		profileLoading: computed(() => profileCall.loading && !profileCall.data),
		profileError: computed(() => profileCall.error),
		reloadProfile: () => profileCall.reload(),

		/** Change what a new account of the tenant starts with. */
		updateTenant: async (changes: MailTenantChanges): Promise<void> => {
			await submitOrThrow(updateCall, { ...scope(), ...changes })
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
