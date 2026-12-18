import { useCall } from 'frappe-ui'
import { API, method } from '@/api/methods'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'
import { formatDate } from '@/lib/format'
import type { BadgeTheme } from '@/lib/status'
import { __ } from '@/lib/translate'
import type { CreditTransferRow, CreditTransfers } from '@/types/billing'

const transfers = useCall<CreditTransfers, { team: string }>({
	url: method(API.creditTransfers),
	params: teamParams,
	immediate: false,
	refetch: true,
})
whenTeamReady(() => transfers.reload())

const requestCall = useCall<
	{ name: string; objection_deadline: string },
	{ team: string; to_team: string; amount: number; reason: string }
>({
	url: method(API.requestCreditTransfer),
	method: 'POST',
	immediate: false,
})

const objectCall = useCall<null, { name: string; reason: string }>({
	url: method(API.objectToCreditTransfer),
	method: 'POST',
	immediate: false,
})

const STATUS_THEME: Record<CreditTransferRow['status'], BadgeTheme> = {
	Pending: 'blue',
	'On Hold': 'amber',
	'Awaiting Approval': 'amber',
	Completed: 'green',
	Rejected: 'gray',
	Failed: 'red',
}

function direction(row: CreditTransferRow): string {
	return row.is_outgoing
		? __('To {0}', [row.to_team_title || row.to_team])
		: __('From {0}', [row.team_title || row.team])
}

function note(row: CreditTransferRow): string {
	if (row.status === 'Pending')
		return __('Moves on {0} unless someone objects', [
			formatDate(row.objection_deadline),
		])
	if (row.status === 'On Hold') return __('On hold: {0}', [row.objection || ''])
	if (row.status === 'Awaiting Approval')
		return __('Support is reviewing it, up to 2 working days')
	if (row.status === 'Failed') return row.error || ''
	return row.reason
}

export function useCreditTransfers() {
	return {
		transfers,
		statusTheme: (row: CreditTransferRow) => STATUS_THEME[row.status],
		direction,
		note,
		requestCall,
		objectCall,
		async request(toTeam: string, amount: number, reason: string) {
			await requestCall.submit({
				...teamParams(),
				to_team: toTeam,
				amount,
				reason,
			})
			if (requestCall.error) throw requestCall.error
			transfers.reload()
		},
		async object(name: string, reason: string) {
			await objectCall.submit({ name, reason })
			if (objectCall.error) throw objectCall.error
			transfers.reload()
		},
	}
}
