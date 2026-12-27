import { frappeRequest, useCall } from 'frappe-ui'
import { computed, ref } from 'vue'
import { API, method, methodV1 } from '@/api/methods'
import { useAuth } from '@/composables/useAuth'
import { useFrappeEventListener } from '@/composables/useFrappeRealtime'
import type { Team } from '@/types/api'

const STORAGE_KEY = 'central.console.activeTeam'
const IMPERSONATION_KEY = 'central.console.viewAs'
// The Team form in Desk writes this key too, so the reason is typed once.
const SUPPORT_REASON_KEY = 'central.console.supportReason'

function storedTeam(): string | null {
	try {
		return localStorage.getItem(STORAGE_KEY)
	} catch {
		return null
	}
}

// A System Manager or a Support Operator opens the console as a team from Desk or a
// Helpdesk ticket with ?view_as=<team>. It lives for this tab only, so the operator's
// own stored team stays untouched.
function readImpersonatedTeam(): string | null {
	const url = new URL(window.location.href)
	const team = url.searchParams.get('view_as')
	if (team) {
		url.searchParams.delete('view_as')
		window.history.replaceState(window.history.state, '', url)
	}
	try {
		if (team) sessionStorage.setItem(IMPERSONATION_KEY, team)
		return sessionStorage.getItem(IMPERSONATION_KEY)
	} catch {
		return team
	}
}

function clearImpersonation(): void {
	try {
		sessionStorage.removeItem(IMPERSONATION_KEY)
		sessionStorage.removeItem(SUPPORT_REASON_KEY)
	} catch {
		/* storage unavailable: the impersonation ends with the page */
	}
}

// An email link names the team that owns its page with ?team=<team>. A guest keeps it
// in the URL, so the sign-in redirect carries it to the signed-in page.
function readLinkedTeam(): string | null {
	if (useAuth().isGuest.value) return null
	const url = new URL(window.location.href)
	const team = url.searchParams.get('team')
	if (team) {
		url.searchParams.delete('team')
		window.history.replaceState(window.history.state, '', url)
	}
	return team
}

function readLinkedTicket(): string | null {
	const url = new URL(window.location.href)
	const ticket = url.searchParams.get('ticket')
	if (ticket === null) return null
	url.searchParams.delete('ticket')
	window.history.replaceState(window.history.state, '', url)
	return /^\d+$/.test(ticket) ? ticket : null
}

function getTicketReason(ticket: string): string {
	return `Investigating ticket ${ticket}`
}

/** Keep the reason for this tab, so opening a server does not ask for it again. */
export function rememberSupportReason(reason: string): void {
	try {
		sessionStorage.setItem(SUPPORT_REASON_KEY, reason)
	} catch {
		/* storage unavailable: the dialog starts empty */
	}
}

/** The reason to suggest for opening a server: the one given in this tab, else the ticket
 *  that gave support access to it. */
function getSupportReason(server: string): string {
	try {
		const reason = sessionStorage.getItem(SUPPORT_REASON_KEY)
		if (reason) return reason
	} catch {
		/* storage unavailable: use the ticket */
	}
	const team = teamsCall.data?.find((t) => t.name === impersonatedTeam)
	const ticket = team?.support_servers?.find((s) => s.name === server)?.ticket
	return ticket ? getTicketReason(ticket) : ''
}

const isImpersonationLinked = new URL(window.location.href).searchParams.has(
	'view_as',
)
const linkedTicket = readLinkedTicket()
if (linkedTicket) rememberSupportReason(getTicketReason(linkedTicket))
const impersonatedTeam = readImpersonatedTeam()
const linkedTeam = readLinkedTeam()
const activeTeam = ref<string | null>(
	impersonatedTeam ?? linkedTeam ?? storedTeam(),
)

function selectTeam(name: string | null) {
	activeTeam.value = name
	try {
		if (name) localStorage.setItem(STORAGE_KEY, name)
		else localStorage.removeItem(STORAGE_KEY)
	} catch {
		/* storage unavailable (private mode) — in-memory selection still works */
	}
}

function switchTeam(name: string | null): void {
	if (name === activeTeam.value) return
	if (impersonatedTeam && name !== impersonatedTeam) clearImpersonation()

	try {
		if (name) localStorage.setItem(STORAGE_KEY, name)
		else localStorage.removeItem(STORAGE_KEY)
	} catch {
		throw new Error(
			'Could not save the selected team. Allow browser storage and try again.',
		)
	}

	const path = window.location.pathname
	// The old team's server and filters do not exist in the new team.
	const isServerPage =
		path === '/dashboard/servers' ||
		(path.startsWith('/dashboard/servers/') &&
			path !== '/dashboard/servers/snapshots')
	if (isServerPage) {
		window.location.replace('/dashboard/servers')
	} else if (path.startsWith('/dashboard/object-storage/')) {
		window.location.replace('/dashboard/object-storage')
	} else if (path.startsWith('/dashboard/mail/')) {
		window.location.replace('/dashboard/mail')
	} else {
		window.location.reload()
	}
}

const teamsCall = useCall<Team[], { view_as?: string }>({
	url: method(API.myTeams),
	params: () => (impersonatedTeam ? { view_as: impersonatedTeam } : {}),
	// Settle the active team once we know the roster: keep a linked team the user belongs
	// to, then a valid stored choice, otherwise fall back to the first team.
	onSuccess: (teams: Team[]) => {
		const names = teams.map((t) => t.name)
		if (impersonatedTeam && !names.includes(impersonatedTeam)) {
			if (isImpersonationLinked)
				return void openSupportSession(impersonatedTeam)
			clearImpersonation()
		}
		if (linkedTeam && activeTeam.value === linkedTeam) {
			if (names.includes(linkedTeam)) selectTeam(linkedTeam)
			else activeTeam.value = storedTeam()
		}
		if (!activeTeam.value || !names.includes(activeTeam.value)) {
			const usable = teams.find((team) => team.status === 'Active') ?? teams[0]
			selectTeam(usable?.name ?? null)
		}
	},
})

/** A Support Operator sees a team only in a support session. A link opens one, as
 *  Impersonate Team Owner in Desk does, then the console loads again with the team. */
async function openSupportSession(team: string): Promise<void> {
	try {
		await frappeRequest({
			url: methodV1(API.impersonateTeamOwner),
			method: 'POST',
			params: {
				team,
				reason: linkedTicket
					? getTicketReason(linkedTicket)
					: 'Opened from a support link',
				notify_owner: 0,
			},
		})
	} catch {
		clearImpersonation()
	}
	window.location.reload()
}

/** Leave the impersonated team and go back to it in Desk. A read-only view is a support
 *  session, which ends on the server first, so the operator's access stops now. */
async function endImpersonation(): Promise<void> {
	const team = teamsCall.data?.find((t) => t.name === impersonatedTeam)
	if (team?.is_read_only) {
		await frappeRequest({
			url: methodV1(API.endSupportSession),
			method: 'POST',
			params: { team: team.name },
		})
	}
	clearImpersonation()
	window.location.assign(
		`/desk/team/${encodeURIComponent(impersonatedTeam ?? '')}`,
	)
}

/** Select a team the caller just created. No page has read another team's data yet. */
async function adoptNewTeam(name: string): Promise<void> {
	selectTeam(name)
	await teamsCall.reload()
}

/** Drop a team a manager removed this user from. The active team reloads the console
 *  from the start, so no page keeps showing that team's data. */
export function useTeamRemovalRealtime(): void {
	useFrappeEventListener<{ team: string }>(
		'team_membership_removed',
		({ team }) => {
			if (team !== activeTeam.value) {
				teamsCall.reload()
				return
			}

			selectTeam(null)
			window.location.replace('/dashboard')
		},
	)
}

// Resolves once my_teams has settled the active team. Router + team-scoped reads
// await this so atlas/iam calls never fire with a missing team (multi-team users
// get "Specify a team." from central.iam.resolve_team).
export const sessionReady = teamsCall.promise

export function useSession() {
	return {
		teams: computed<Team[]>(() => teamsCall.data ?? []),
		loading: computed(() => teamsCall.loading),
		error: computed(() => teamsCall.error),
		// False until my_teams answers, so "no teams" is never read from a pending call.
		isLoaded: computed(() => teamsCall.data != null),
		activeTeam,
		activeTeamLabel: computed(
			() =>
				(teamsCall.data ?? []).find((t) => t.name === activeTeam.value)
					?.label ?? 'Frappe Cloud',
		),
		activeTeamLogo: computed(
			() =>
				(teamsCall.data ?? []).find((t) => t.name === activeTeam.value)?.logo ??
				null,
		),
		/** Null until my_teams answers. */
		isTeamInAppBillingOn: computed(
			() =>
				(teamsCall.data ?? []).find((t) => t.name === activeTeam.value)
					?.allow_in_app_billing ?? null,
		),
		impersonatedTeam: computed(
			() =>
				(teamsCall.data ?? []).find(
					(t) => t.is_impersonated && t.name === activeTeam.value,
				) ?? null,
		),
		isActiveTeamSuspended: computed(
			() =>
				(teamsCall.data ?? []).find((t) => t.name === activeTeam.value)
					?.status === 'Suspended',
		),
		endImpersonation,
		getSupportReason,
		setActiveTeam: switchTeam,
		adoptNewTeam,
		reload: () => teamsCall.reload(),
	}
}
