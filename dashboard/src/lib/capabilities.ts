import { capitalise } from '@/lib/format'
import type { CapabilityInfo } from '@/types/api'

// Display-only grouping by capability prefix; the slugs sent to the backend are
// unchanged.
const CATEGORY_LABEL: Record<string, string> = {
	billing: 'Billing',
	team: 'Team',
	service: 'Services',
	support: 'Support',
	server: 'Servers',
	cluster: 'Servers',
}
const CATEGORY_ORDER = ['Billing', 'Team', 'Services', 'Support', 'Servers']

/** The capabilities Central can grant on one server rather than the whole team. */
export type ServerCapability =
	| 'server:view'
	| 'server:power'
	| 'server:network'
	| 'server:resize'
	| 'server:snapshot'
	| 'server:terminate'
	| 'server:console'

/** A row that carries the caller's capabilities on its own server. */
export interface ServerAccess {
	capabilities?: ServerCapability[] | null
	/** The server runs a free trial: its site works, and server access waits for an upgrade. */
	is_access_locked?: boolean
	status?: string | null
}

/** Why a server action is off on a free trial server. */
export const ACCESS_LOCKED_REASON = 'Not in the free trial. Upgrade to use it.'

/** The server actions the caller may take. */
export interface ServerActions {
	/** Sign in to the server's bench or site, which is an Administrator session. */
	open: boolean
	power: boolean
	/** Change the firewall, public addresses, and WireGuard access. */
	network?: boolean
	resize: boolean
	snapshot: boolean
	terminate: boolean
	console?: boolean
	/** SSH, the web console, Pilot and snapshots wait for an upgrade. */
	isAccessLocked?: boolean
}

/** What the caller may do on this row's server. Central sends each row its own
 *  capabilities, because a member can be scoped to some servers only. A row without
 *  them, such as a creation in flight, falls back to the team-level actions. */
export function getServerActions(
	row: ServerAccess | null | undefined,
	teamActions: ServerActions,
): ServerActions {
	// A terminated server stays listed for the record and takes no action.
	if (row?.status === 'Terminated')
		return {
			open: false,
			power: false,
			network: false,
			resize: false,
			snapshot: false,
			terminate: false,
			console: false,
		}

	const caps = row?.capabilities
	const isAccessLocked = !!row?.is_access_locked
	if (!caps) return { ...teamActions, isAccessLocked }
	return {
		isAccessLocked,
		open: caps.includes('server:console'),
		power: caps.includes('server:power'),
		network: caps.includes('server:network'),
		resize: caps.includes('server:resize'),
		snapshot: caps.includes('server:snapshot'),
		terminate: caps.includes('server:terminate'),
		console: caps.includes('server:console'),
	}
}

export interface CapabilityCategory {
	label: string
	caps: CapabilityInfo[]
}

/** Bucket `palette` by capability prefix (billing / team / services / servers).
 *  Unknown prefixes get their own bucket after the known ones. */
export function groupCapabilitiesByCategory(
	palette: CapabilityInfo[],
): CapabilityCategory[] {
	const byLabel = new Map<string, CapabilityInfo[]>()
	for (const cap of palette) {
		const prefix = cap.name.split(':')[0]
		const label =
			CATEGORY_LABEL[prefix] ??
			capitalise(prefix.replace(/_/g, ' ').toLowerCase())
		const list = byLabel.get(label) ?? []
		list.push(cap)
		byLabel.set(label, list)
	}
	const known = CATEGORY_ORDER.filter((l) => byLabel.has(l))
	const rest = [...byLabel.keys()].filter((l) => !CATEGORY_ORDER.includes(l))
	return [...known, ...rest].map((label) => ({
		label,
		caps: byLabel.get(label)!,
	}))
}

/** Backend capability descriptions end with a full stop; in the role builder
 *  and the capability panel they read as list items, so drop it for display. */
export function capabilityLabel(cap: CapabilityInfo): string {
	const label = cap.description.replace(/\.\s*$/, '')
	return /^[A-Z][A-Z_]+$/.test(label)
		? capitalise(label.replace(/_/g, ' ').toLowerCase())
		: label
}

// The area nouns for derived role descriptions, in reading order.
const CATEGORY_NOUN: Record<string, string> = {
	billing: 'billing',
	team: 'team',
	service: 'services',
	support: 'support',
	server: 'servers',
	cluster: 'servers',
}
const NOUN_ORDER = ['billing', 'team', 'services', 'support', 'servers']

function listOf(items: string[]): string {
	if (items.length <= 2) return items.join(' and ')
	return `${items.slice(0, -1).join(', ')}, and ${items[items.length - 1]}`
}

/** One sentence for a capability set — "Manage servers; view billing". An area
 *  with any act-on capability reads "manage", a view-only area reads "view". */
export function describeCapabilities(caps: string[]): string {
	const level = new Map<string, 'manage' | 'view'>()
	for (const cap of caps) {
		const [prefix, action] = cap.split(':')
		const noun = CATEGORY_NOUN[prefix] ?? prefix
		const manages = action !== 'view' || level.get(noun) === 'manage'
		level.set(noun, manages ? 'manage' : 'view')
	}
	const rank = (n: string) => {
		const i = NOUN_ORDER.indexOf(n)
		return i === -1 ? NOUN_ORDER.length : i
	}
	const nouns = [...level.keys()].sort((a, b) => rank(a) - rank(b))
	const managed = nouns.filter((n) => level.get(n) === 'manage')
	const viewed = nouns.filter((n) => level.get(n) === 'view')
	const parts: string[] = []
	if (managed.length) parts.push(`Manage ${listOf(managed)}`)
	if (viewed.length)
		parts.push(`${managed.length ? 'view' : 'View'} ${listOf(viewed)}`)
	return parts.join('; ') || 'No capabilities'
}
