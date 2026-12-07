import { call, frappeRequest, useCall } from 'frappe-ui'
import type { Ref } from 'vue'
import { computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { API, method, methodV1 } from '@/api/methods'
import type { PayerChange } from '@/components/partners/PayerChangeDialog.vue'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'
import { getErrorMessage } from '@/lib/feedback'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'
import type {
	CustomerSummary,
	PartnerLink,
	PartnerPayer,
	PartnerPreview,
	PartnerRequest,
	PartnerRequestType,
	PartnerRole,
	TeamCustomers,
} from '@/types/api'

/** The active team's partner, for the customer side. */
export function useTeamPartner() {
	const partnerCall = useCall<PartnerLink | null, { team: string }>({
		url: method(API.getTeamPartner),
		params: teamParams,
		refetch: true,
		immediate: false,
	})
	whenTeamReady(() => partnerCall.reload())

	return {
		link: computed(() => partnerCall.data ?? null),
		loading: computed(() => partnerCall.loading),
		error: computed(() =>
			partnerCall.error
				? getErrorMessage(partnerCall.error, "Your partner couldn't be loaded.")
				: '',
		),
		reload: () => partnerCall.reload(),
	}
}

/** The active partner team's code and customers, for the partner side. */
export function useTeamCustomers() {
	const customersCall = useCall<TeamCustomers, { team: string }>({
		url: method(API.getTeamCustomers),
		params: teamParams,
		refetch: true,
		immediate: false,
	})
	whenTeamReady(() => customersCall.reload())

	return {
		customers: computed(() => customersCall.data ?? null),
		loading: computed(() => customersCall.loading),
		error: computed(() =>
			customersCall.error
				? getErrorMessage(
						customersCall.error,
						"Your customers couldn't be loaded.",
					)
				: '',
		),
		reload: () => customersCall.reload(),
	}
}

/** One customer of the active partner team, for its Customer page. */
export function useCustomerSummary(link: Ref<string>) {
	const summaryCall = useCall<CustomerSummary, { link: string }>({
		url: method(API.getCustomerSummary),
		params: () => ({ link: link.value }),
		refetch: true,
	})

	return {
		customer: computed(() => summaryCall.data ?? null),
		loading: computed(() => summaryCall.loading),
		error: computed(() =>
			summaryCall.error
				? getErrorMessage(
						summaryCall.error,
						"This customer couldn't be loaded.",
					)
				: '',
		),
		reload: () => summaryCall.reload(),
	}
}

/** The requests on one link, for the customer side. */
export function usePartnerRequests(link: Ref<string | null>) {
	const requestsCall = useCall<PartnerRequest[], { link: string }>({
		url: method(API.getPartnerRequests),
		params: () => ({ link: link.value ?? '' }),
		refetch: true,
		immediate: false,
	})
	watch(link, (name) => name && requestsCall.reload(), { immediate: true })

	return {
		requests: computed(() => requestsCall.data ?? []),
		error: computed(() =>
			requestsCall.error
				? getErrorMessage(
						requestsCall.error,
						"Your partner's requests couldn't be loaded.",
					)
				: '',
		),
		reload: () => requestsCall.reload(),
	}
}

export function setPartnerSpendingLimit(
	link: string,
	owner: LimitOwner,
	spendingLimit: number,
): Promise<PartnerLink> {
	return call<PartnerLink>(API.setPartnerSpendingLimit, {
		link,
		owner,
		spending_limit: spendingLimit,
	})
}

export function requestPartnerChange(
	link: string,
	requestType: PartnerRequestType,
	reason: string,
	amount = 0,
): Promise<PartnerRequest> {
	return call<PartnerRequest>(API.requestPartnerChange, {
		link,
		request_type: requestType,
		reason,
		amount,
	})
}

export function answerPartnerRequest(
	request: string,
	approve: boolean,
	approvedAmount?: number,
): Promise<PartnerRequest> {
	return call<PartnerRequest>(API.answerPartnerRequest, {
		request,
		approve,
		approved_amount: approvedAmount,
	})
}

export function findPartner(
	team: string,
	code: string,
): Promise<PartnerPreview> {
	return frappeRequest<PartnerPreview>({
		url: methodV1(API.getPartnerByCode),
		method: 'GET',
		params: { team, code },
	})
}

export function addPartner(
	team: string,
	code: string,
	reference: string | null,
): Promise<PartnerLink> {
	return call<PartnerLink>(API.addPartner, { team, code, reference })
}

export function endPartnerLink(
	link: string,
	reason: string,
): Promise<PartnerLink> {
	return call<PartnerLink>(API.endPartnerLink, { link, reason })
}

export function setPartnerRole(
	link: string,
	role: PartnerRole,
): Promise<PartnerLink> {
	return call<PartnerLink>(API.setPartnerRole, { link, role })
}

export function setPartnerPayer(
	link: string,
	payer: PartnerPayer,
): Promise<PartnerLink> {
	return call<PartnerLink>(API.setPartnerPayer, { link, payer })
}

/** The partner a Frappe Connect link asks to add: `/dashboard/partner?code=&reference=`. The
 *  values stay in the URL until they are used, so they survive sign-up and onboarding. */
export function usePartnerLinkIntent() {
	const route = useRoute()
	const router = useRouter()

	const read = (key: string): string => {
		const value = route.name === 'Partner' ? route.query[key] : undefined
		return typeof value === 'string' ? value : ''
	}

	return {
		code: computed(() => read('code')),
		reference: computed(() => read('reference') || null),
		clear: () => router.replace({ query: {} }),
	}
}

function isoDate(date: Date): string {
	const month = String(date.getMonth() + 1).padStart(2, '0')
	const day = String(date.getDate()).padStart(2, '0')
	return `${date.getFullYear()}-${month}-${day}`
}

/** The 1st of next month: when a change of who pays takes effect. */
export function nextPayerChangeDay(): string {
	const today = new Date()
	return isoDate(new Date(today.getFullYear(), today.getMonth() + 1, 1))
}

/** Whether the partner pays the customer team's usage today. */
export function isPartnerPaying(link: PartnerLink): boolean {
	const today = isoDate(new Date())
	const from = link.partner_pays_from
	const until = link.partner_pays_until
	return Boolean(from && from <= today && (!until || until >= today))
}

/** The team whose limit it is: the partner's spending limit, or the customer's budget. */
export type LimitOwner = 'Partner' | 'Customer'

/** The owner of the limit that applies today, and the owner and first day of the limit that
 *  applies after a change of who pays. The team that pays on a day owns that day's limit. */
export interface PartnerLimits {
	current: LimitOwner
	next: { owner: LimitOwner; from: string } | null
}

export function getPartnerLimits(link: PartnerLink): PartnerLimits {
	if (!isPartnerPaying(link))
		return {
			current: 'Customer',
			next:
				link.payer === 'Partner' && link.partner_pays_from
					? { owner: 'Partner', from: link.partner_pays_from }
					: null,
		}
	return {
		current: 'Partner',
		next:
			link.payer !== 'Partner' && link.partner_pays_until
				? { owner: 'Customer', from: dayAfter(link.partner_pays_until) }
				: null,
	}
}

export function getLimitAmount(link: PartnerLink, owner: LimitOwner): number {
	return owner === 'Partner' ? link.spending_limit : link.partner_budget
}

function dayAfter(day: string): string {
	const date = new Date(`${day}T00:00:00`)
	date.setDate(date.getDate() + 1)
	return isoDate(date)
}

export type PartnerPayerAction = 'accept' | 'decline' | 'stop'

/** A partner's answer to a pay request, or its stop, with the words it confirms.
 *  `currency` is the partner team's, which the customer's prices move to. */
export function getPartnerPayerChange(
	link: PartnerLink,
	action: PartnerPayerAction,
	currency: string,
): PayerChange {
	const customer = link.customer_name
	const startDay = formatDate(nextPayerChangeDay())
	if (action === 'accept')
		return {
			link: link.name,
			payer: 'Partner',
			title: __('Pay for {0}', [customer]),
			message: __(
				"From {0}, {1}'s usage is on your monthly invoice in {2}, and its prices show in {2}.",
				[startDay, customer, currency],
			),
			confirmLabel: __('Accept'),
		}
	if (action === 'decline')
		return {
			link: link.name,
			payer: 'Customer',
			title: __('Decline the request'),
			message: __('{0} keeps paying for its own usage.', [customer]),
			confirmLabel: __('Decline'),
			isDestructive: true,
		}
	return {
		link: link.name,
		payer: 'Customer',
		title: __('Stop paying for {0}', [customer]),
		message: isPartnerPaying(link)
			? __('{0} pays for its own usage from {1}.', [customer, startDay])
			: __('You will not start paying for {0}.', [customer]),
		confirmLabel: __('Stop paying'),
		isDestructive: true,
	}
}
