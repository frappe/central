import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'
import { successToast } from '@/lib/feedback'
import { submitOrThrow } from '@/lib/frappeCall'
import { __ } from '@/lib/translate'
import type { Mail, MailTenant } from '@/types/mail'

// The team's mail, served by Mailroom: one Mail Tenant for each mail region where mail is on.
// Mail regions are Mailroom's own. They are not the regions of servers.
// One module-level composable, so the Mail page and its detail pages share one fetch.
// The server checks every capability again.

const { activeTeam } = useSession()

const mailCall = useCall<Mail, { team: string }>({
	url: method(API.mail),
	params: teamParams,
	immediate: false,
	refetch: true,
})

whenTeamReady(() => mailCall.reload())

const enableCall = useCall<
	{ name: string },
	{ team: string; mail_region: string }
>({
	url: method(API.enableMail),
	method: 'POST',
	immediate: false,
})

const disableCall = useCall<{ name: string }, { team: string; tenant: string }>(
	{ url: method(API.disableMail), method: 'POST', immediate: false },
)

/** The parameters every call for one Mail Tenant carries. */
export const mailTenantParams = (tenant: string) => () => ({
	team: activeTeam.value!,
	tenant,
})

const tenants = computed(() => mailCall.data?.tenants ?? [])
const regions = computed(() => mailCall.data?.regions ?? [])

/** A mail region's name for a person: the title Mailroom gave it, else its code. */
export const mailRegionLabel = (code: string): string =>
	regions.value.find((item) => item.code === code)?.title ||
	tenants.value.find((item) => item.mail_region === code)?.mail_region_title ||
	code

export const useMail = () => ({
	tenants,
	regions,
	/** The regions where this team can still turn mail on. */
	openRegions: computed(() =>
		regions.value.filter(
			(region) =>
				!tenants.value.some((item) => item.mail_region === region.code),
		),
	),
	unavailable: computed(() => !!mailCall.data?.unavailable),
	loading: computed(() => mailCall.loading && !mailCall.data),
	error: computed(() => mailCall.error),
	reload: () => mailCall.reload(),

	tenantIn: (region: string): MailTenant | undefined =>
		tenants.value.find((item) => item.mail_region === region),

	/** Turn mail on in a region, or finish a setup that did not complete. */
	enableMail: async (region: string): Promise<void> => {
		try {
			await submitOrThrow(enableCall, {
				team: activeTeam.value!,
				mail_region: region,
			})
			successToast(__('Mail is on in {0}', [mailRegionLabel(region)]))
		} finally {
			// A setup that failed leaves a pending tenant behind, which the page offers to finish.
			await mailCall.reload()
		}
	},

	disableMail: async (tenant: MailTenant): Promise<void> => {
		await submitOrThrow(disableCall, {
			team: activeTeam.value!,
			tenant: tenant.name,
		})
		successToast(
			__('Mail is off in {0}', [mailRegionLabel(tenant.mail_region)]),
		)
		await mailCall.reload()
	},
})
