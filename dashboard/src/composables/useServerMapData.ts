import { useCall } from 'frappe-ui'
import { computed, onScopeDispose, watch } from 'vue'
import { API, method } from '@/api/methods'
import { useFrappeDocEventListener } from '@/composables/useFrappeRealtime'
import type { VirtualMachineRow } from '@/composables/useServers'
import { useSession } from '@/composables/useSession'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'
import {
	getErrorMessage,
	infoToast,
	isAbortError,
	reportError,
	successToast,
} from '@/lib/feedback'
import type { ActionStatus } from '@/types/serverCreation'

// The team's whole fleet in one read — its servers and its self-serve sites (each a
// 1:1-backed VM), so the map/panel unify them from a single call. The map clusters and
// filters client-side, so unlike the reportview-backed useServers list there is no
// pagination. Reads go through central.api.servers.registry (server:view gated,
// unpaginated by design), and a region's state reports keep it fresh.

// A site is a VM peer of a server: `name` is the FQDN (stable id + terminate key),
// `subdomain` the user-entered display name (e.g. "demo.in").
export interface SiteRow {
	name: string
	subdomain: string | null
	status: string
	region: string | null
	url: string | null
	/** The machine this site is. Its power and terminate actions act on this. */
	server: string | null
	// Transitional label while a site action is in flight (see VirtualMachineRow.pending_action).
	pending_action?: string | null
}

// A creation Central is still working on. It has no server row until its region accepts
// one, so it travels beside the fleet rather than inside it.
export type CreationRow = ActionStatus & { requested_by: string }

type RegistryResponse = {
	team: string
	servers: VirtualMachineRow[]
	sites: SiteRow[]
	creations: CreationRow[]
}

const { activeTeam } = useSession()

const registry = useCall<RegistryResponse, { team: string }>({
	url: method(API.registry),
	params: teamParams,
	refetch: true,
	immediate: false,
})

whenTeamReady(() => registry.reload())

// The socket is only reachable from component scope, so each consumer registers
// its own (self-disposing) listener — this shared timer coalesces them so
// simultaneous consumers still cause exactly one reload per event burst.
let reloadTimer: number | undefined
function reloadOnce(): void {
	window.clearTimeout(reloadTimer)
	reloadTimer = window.setTimeout(() => registry.reload(), 150)
}

// What a state is worth telling someone who is not looking at the row. A state left out
// here is a step on the way somewhere, and announcing it would only be noise.
const ANNOUNCED: Record<string, (label: string) => void> = {
	Running: (label) => successToast(`${label} is running.`),
	Stopped: (label) => infoToast(`${label} is stopped.`),
	Terminated: (label) => infoToast(`${label} was terminated.`),
	Failed: (label) => reportError(`${label} failed. Open it to see why.`),
}

interface SeenState {
	status: string
	label: string
}

// How each server was last seen. Null until the first read for this team lands, because
// a first sighting is not a change and must not announce itself.
let lastSeen: Map<string, SeenState> | null = null

function announceStateChanges(data: RegistryResponse | null | undefined): void {
	if (!data) return
	// A site's status is its server's, so a server that runs a site is announced once, by the site.
	const siteLabels = new Map(
		data.sites.map((site) => [site.server, site.subdomain || site.name]),
	)
	const current = new Map<string, SeenState>()
	for (const server of data.servers)
		if (server.status)
			current.set(server.name, {
				status: server.status,
				label: siteLabels.get(server.name) || server.title || server.name,
			})

	for (const [name, state] of current) {
		const previous = lastSeen?.get(name)
		if (previous && previous.status !== state.status)
			ANNOUNCED[state.status]?.(state.label)
	}
	lastSeen = current
}

// A different team is a different fleet, so nothing carried over from the last one is a
// change worth announcing.
watch(activeTeam, () => {
	lastSeen = null
})
watch(
	() => registry.data,
	(data) => announceStateChanges(data),
)

export function useServerMapData() {
	// Central publishes into the active team's room whenever one of its servers moves,
	// so a state report, a power action or a resize lands here without polling. The
	// payload is identity only: this feed stays the single source of truth, and the
	// shared debounce coalesces a burst of events into one reload.
	useFrappeDocEventListener(
		'Team',
		activeTeam,
		'server_state_changed',
		reloadOnce,
	)
	// The invalidation listener self-disposes per scope; clear the shared debounce
	// too so a pending reload never fires into a torn-down singleton.
	onScopeDispose(() => window.clearTimeout(reloadTimer))

	return {
		// The fleet list shows terminated servers and sites for the record. Every other
		// consumer acts on a server, so it reads only the live ones.
		fleetServers: computed<VirtualMachineRow[]>(
			() => registry.data?.servers ?? [],
		),
		fleetSites: computed<SiteRow[]>(() => registry.data?.sites ?? []),
		servers: computed<VirtualMachineRow[]>(() =>
			(registry.data?.servers ?? []).filter(
				(server) => server.status !== 'Terminated',
			),
		),
		sites: computed<SiteRow[]>(() =>
			(registry.data?.sites ?? []).filter(
				(site) => site.status !== 'Terminated',
			),
		),
		creations: computed<CreationRow[]>(() => registry.data?.creations ?? []),
		// False only until the first answer for this team lands. A form that must not
		// start a second creation waits for this before it enables its button.
		loaded: computed(() => !!registry.data),
		loading: computed(() => registry.loading),
		error: computed(() => {
			if (!registry.error || isAbortError(registry.error)) return null
			return getErrorMessage(registry.error, "Couldn't load servers.")
		}),
		reload: () => registry.reload(),
	}
}
