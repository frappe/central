import { useCall, useList } from 'frappe-ui'
import { computed, onScopeDispose, watch } from 'vue'
import { API, method } from '@/api/methods'
import { useBusyRunner } from '@/composables/useBusyRunner'
import { useCapabilities } from '@/composables/useCapabilities'
import { useFrappeDocEventListener } from '@/composables/useFrappeRealtime'
import { useSession } from '@/composables/useSession'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'
import { getErrorMessage, isAbortError } from '@/lib/feedback'
import { submitOrThrow } from '@/lib/frappeCall'
import type { InvitationRow } from '@/types/api'

// The active team's invitations — the manager's view (gated server-side on
// team:manage_members). Resend extends the expiry and re-emails; revoke kills a
// pending invite. One invitation mutates at a time; `busy` holds its name.

const invitationsCall = useList<InvitationRow>({
	doctype: 'Team Invitation',
	fields: [
		'name',
		'email',
		'role',
		'resource_type',
		'resource_name',
		'status',
		'invited_by',
		'expires_on',
		'accepted_by',
		'accepted_at',
		'creation',
	],
	filters: teamParams,
	orderBy: 'creation desc',
	limit: 1000,
	refetch: true,
	immediate: false,
})

// The roster shows pending invites inline, so this module now loads on the Teams
// page for everyone. Wait for the capability rather than issuing a read that the
// Team Invitation permission hooks will correctly deny.
const { canManageMembers } = useCapabilities()
whenTeamReady(() => {
	if (canManageMembers.value) invitationsCall.reload()
})
watch(canManageMembers, (can, was) => {
	if (can && !was) invitationsCall.reload()
})

// Losing the capability — a demotion, or a switch to a team you don't manage —
// has to take the fetched rows with it: they carry invitees' emails,
// roles and resource scopes, and this call's data outlives any one page. Every
// read below is gated on the live capability rather than on what was fetched
// while it still held.

const resendCall = useCall<{ expires_on: string }, { invitation: string }>({
	url: method(API.resendInvitation),
	method: 'POST',
	immediate: false,
})
const revokeCall = useCall<{ revoked: boolean }, { invitation: string }>({
	url: method(API.revokeInvitation),
	method: 'POST',
	immediate: false,
})

const { busy, run } = useBusyRunner()

export function useTeamInvitations() {
	const reload = () => {
		if (canManageMembers.value) invitationsCall.reload()
	}
	// Another manager's invite, or the invitee's answer, shows without a page reload.
	// The team room, not the global doctype room, so no other tenant's change arrives here.
	const { activeTeam } = useSession()
	let reloadTimer: number | undefined
	useFrappeDocEventListener('Team', activeTeam, 'activity_changed', () => {
		window.clearTimeout(reloadTimer)
		reloadTimer = window.setTimeout(reload, 300)
	})
	onScopeDispose(() => window.clearTimeout(reloadTimer))

	function resend(invitation: InvitationRow) {
		return run(
			() => submitOrThrow(resendCall, { invitation: invitation.name }),
			`Resent invite to ${invitation.email}.`,
			invitation.name,
			() => invitationsCall.reload(),
		)
	}

	function revoke(invitation: InvitationRow) {
		return run(
			() => submitOrThrow(revokeCall, { invitation: invitation.name }),
			`Revoked invite to ${invitation.email}.`,
			invitation.name,
			() => invitationsCall.reload(),
		)
	}

	return {
		invitations: computed<InvitationRow[]>(() =>
			canManageMembers.value ? (invitationsCall.data ?? []) : [],
		),
		loading: computed(
			() =>
				canManageMembers.value &&
				(invitationsCall.loading || !invitationsCall.isFinished),
		),
		error: computed(() => {
			if (!canManageMembers.value) return null
			if (!invitationsCall.error || isAbortError(invitationsCall.error))
				return null
			return getErrorMessage(
				invitationsCall.error,
				"Couldn't load invitations.",
			)
		}),
		busy,
		reload,
		resend,
		revoke,
	}
}
