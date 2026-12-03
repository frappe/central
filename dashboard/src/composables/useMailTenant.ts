import { dayjs, useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { mailTenantParams } from '@/composables/useMail'
import { submitOrThrow } from '@/lib/frappeCall'
import type {
	MailActivity,
	MailActivityDay,
	MailLimits,
	MailTenantProfile,
} from '@/types/mail'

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

const DATE = 'YYYY-MM-DD'
const COUNTS = ['sent', 'failed', 'received', 'spam'] as const

export type MailActivityTotals = Record<(typeof COUNTS)[number], number>

/** The mail a Mail Tenant sent and received on each of the last days, oldest first. */
export const useMailActivity = (tenant: string) => {
	const scope = mailTenantParams(tenant)

	const activityCall = useCall<
		MailActivity,
		ReturnType<typeof scope> & { days: number }
	>({
		url: method(API.mailActivity),
		params: () => ({ ...scope(), days: ACTIVITY_DAYS }),
	})

	// Mailroom leaves out a day with no mail. Its day is a day of its own timezone, so
	// the days end at its newest day when that is ahead of the browser's today.
	const days = computed<MailActivityDay[]>(() => {
		const counted = new Map(
			(activityCall.data?.days ?? []).map((day) => [day.date, day]),
		)
		const today = dayjs().format(DATE)
		const newest = activityCall.data?.days[0]?.date ?? today
		const end = dayjs(newest > today ? newest : today)

		return Array.from({ length: ACTIVITY_DAYS }, (_, index) => {
			const date = end.subtract(ACTIVITY_DAYS - 1 - index, 'day').format(DATE)
			return (
				counted.get(date) ?? { date, sent: 0, failed: 0, received: 0, spam: 0 }
			)
		})
	})

	const totals = computed(
		() =>
			Object.fromEntries(
				COUNTS.map((count) => [
					count,
					days.value.reduce((sum, day) => sum + day[count], 0),
				]),
			) as MailActivityTotals,
	)

	return {
		/** False while Mailroom does not count mail. Undefined until it answers. */
		tracked: computed(() => activityCall.data?.tracked),
		days,
		totals,
		activityLoading: computed(() => activityCall.loading && !activityCall.data),
		activityError: computed(() => activityCall.error),
		reloadActivity: () => activityCall.reload(),
	}
}
