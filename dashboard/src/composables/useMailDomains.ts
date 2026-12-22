import { useCall } from 'frappe-ui'
import { computed, ref } from 'vue'
import { API, method } from '@/api/methods'
import { mailTenantParams } from '@/composables/useMail'
import { successToast } from '@/lib/feedback'
import { submitOrThrow } from '@/lib/frappeCall'
import { __ } from '@/lib/translate'
import type {
	MailDnsRecordSet,
	MailDomain,
	MailOwnershipCheck,
} from '@/types/mail'

// Mailroom holds the domains of a Mail Tenant; Central keeps none. Call these in the
// setup of a component that is keyed by the tenant, so a region change starts clean.

export interface MailDomainChanges {
	enabled?: boolean
	catch_all_address?: string
	sub_addressing?: boolean
}

/** A domain takes mail once it is enabled and its DNS records are verified. */
export const isActiveDomain = (domain: MailDomain): boolean =>
	domain.enabled && domain.is_verified

/** The domains of one Mail Tenant, and the two steps that add one. */
export const useMailDomains = (tenant: string) => {
	const scope = mailTenantParams(tenant)
	type DomainScope = ReturnType<typeof scope> & { domain: string }

	const listCall = useCall<MailDomain[], ReturnType<typeof scope>>({
		url: method(API.mailDomains),
		params: scope,
	})
	const checkCall = useCall<MailOwnershipCheck, DomainScope>({
		url: method(API.checkMailDomain),
		immediate: false,
	})
	const createCall = useCall<MailDomain, DomainScope>({
		url: method(API.createMailDomain),
		method: 'POST',
		immediate: false,
	})

	return {
		domains: computed(() => listCall.data ?? []),
		loading: computed(() => listCall.loading && !listCall.data),
		error: computed(() => listCall.error),
		reload: () => listCall.reload(),

		/** The TXT record that proves the team owns `domain`. Nothing is stored. */
		checkDomain: async (domain: string): Promise<MailOwnershipCheck> => {
			await submitOrThrow(checkCall, { ...scope(), domain })
			return checkCall.data!
		},

		/** Add the domain. Mailroom refuses until its ownership record resolves. */
		createDomain: async (domain: string): Promise<MailDomain> => {
			await submitOrThrow(createCall, { ...scope(), domain })
			successToast(__('{0} added', [domain]))
			return createCall.data!
		},
	}
}

/** One domain with its DNS records, and what changes it. */
export const useMailDomain = (tenant: string, name: string) => {
	const scope = mailTenantParams(tenant)
	const domainScope = () => ({ ...scope(), domain: name })
	type DomainScope = ReturnType<typeof domainScope>

	const domainCall = useCall<MailDomain, DomainScope>({
		url: method(API.mailDomain),
		params: domainScope,
	})

	const post = <TData, TParams extends object>(path: string) =>
		useCall<TData, TParams>({
			url: method(path),
			method: 'POST',
			immediate: false,
		})
	const verifyCall = post<MailDnsRecordSet, DomainScope>(API.verifyMailDomain)
	const updateCall = post<MailDomain, DomainScope & MailDomainChanges>(
		API.updateMailDomain,
	)
	const deleteCall = post<{ domain: string }, DomainScope>(API.deleteMailDomain)

	// A check answers the record set alone, so it stands in for the loaded domain's records.
	const checked = ref<MailDnsRecordSet | null>(null)

	return {
		domain: computed(() => domainCall.data),
		loading: computed(() => domainCall.loading && !domainCall.data),
		error: computed(() => domainCall.error),
		reload: () => domainCall.reload(),

		isVerified: computed(
			() => checked.value?.is_verified ?? !!domainCall.data?.is_verified,
		),
		recordGroups: computed(
			() => checked.value?.groups ?? domainCall.data?.dns_record_groups ?? [],
		),
		records: computed(
			() => checked.value?.records ?? domainCall.data?.dns_records ?? [],
		),

		/** Check the DNS records on public resolvers now. */
		verifyDomain: async (): Promise<MailDnsRecordSet> => {
			await submitOrThrow(verifyCall, domainScope())
			checked.value = verifyCall.data!
			return checked.value
		},

		updateDomain: async (changes: MailDomainChanges): Promise<void> => {
			await submitOrThrow(updateCall, { ...domainScope(), ...changes })
			checked.value = null
			await domainCall.reload()
		},

		deleteDomain: async (): Promise<void> => {
			await submitOrThrow(deleteCall, domainScope())
			successToast(__('{0} deleted', [name]))
		},
	}
}
