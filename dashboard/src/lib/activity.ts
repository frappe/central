import dayjs from 'dayjs'
import { dayjsLocal } from 'frappe-ui'
import type { DateRangePreset } from '@/components/common/DateRangeFilter.vue'
import { __ } from '@/lib/translate'
import { formatMemory } from '@/lib/units'
import type {
	ActivityCategory,
	ActivityDetail,
	ActivityEvent,
} from '@/types/activity'

export type StatusTheme = 'green' | 'amber' | 'red' | 'gray'

const EVENT_ICONS: Record<string, string> = {
	'server.created': 'lucide-server',
	'server.started': 'lucide-play',
	'server.stopped': 'lucide-power',
	'server.restarted': 'lucide-rotate-cw',
	'server.resized': 'lucide-maximize-2',
	'server.create_failed': 'lucide-server',
	'server.start_failed': 'lucide-play',
	'server.stop_failed': 'lucide-power',
	'server.restart_failed': 'lucide-rotate-cw',
	'server.resize_failed': 'lucide-maximize-2',
	'server.terminate_failed': 'lucide-trash-2',
	'server.renamed': 'lucide-pencil',
	'server.ssh_console_opened': 'lucide-terminal',
	'server.tty_console_opened': 'lucide-terminal',
	'server.terminated': 'lucide-trash-2',
	'server.updated': 'lucide-sliders-horizontal',
	'server.ssh_keys_changed': 'lucide-key-round',
	'server.kernel_changed': 'lucide-cpu',
	'snapshot.created': 'lucide-camera',
	'snapshot.available': 'lucide-camera',
	'snapshot.failed': 'lucide-camera',
	'snapshot.deleted': 'lucide-trash-2',
	'site.created': 'lucide-globe',
	'site.claimed': 'lucide-globe',
	'site.deleted': 'lucide-trash-2',
	'server.support_access_allowed': 'lucide-shield-check',
	'server.support_access_revoked': 'lucide-shield-off',
	'site.support_access_allowed': 'lucide-shield-check',
	'site.support_access_revoked': 'lucide-shield-off',
	'site.support_signed_in': 'lucide-log-in',
	'domain.created': 'lucide-link',
	'domain.deleted': 'lucide-link-2-off',
	'team.impersonated': 'lucide-shield-check',
	'invitation.created': 'lucide-mail',
	'invitation.resent': 'lucide-mail',
	'invitation.accepted': 'lucide-mail-check',
	'invitation.declined': 'lucide-mail-x',
	'role.created': 'lucide-shield-plus',
	'role.updated': 'lucide-shield',
	'role.deleted': 'lucide-shield-minus',
	'ssh_key.created': 'lucide-key-round',
	'ssh_key.rotated': 'lucide-key-round',
	'ssh_key.deleted': 'lucide-trash-2',
	'ai.enabled': 'lucide-bot',
	'ai.key_created': 'lucide-key-round',
	'ai.key_revoked': 'lucide-trash-2',
	'ai.key_cap_changed': 'lucide-gauge',
	'ai.prompt_logging_changed': 'lucide-file-text',
	'ai.key_alert_changed': 'lucide-bell',
}

const CATEGORY_ICONS: Record<ActivityCategory, string> = {
	action: 'lucide-zap',
	configuration: 'lucide-sliders-horizontal',
	snapshot: 'lucide-camera',
	site: 'lucide-globe',
	team: 'lucide-users',
	member: 'lucide-user-round',
	access: 'lucide-key-round',
	ai: 'lucide-bot',
}

/** Specific icon for each event, falling back to its category. */
export function getEventIcon(event: ActivityEvent): string {
	return (
		EVENT_ICONS[event.event] ?? CATEGORY_ICONS[event.category] ?? 'lucide-cpu'
	)
}

const STATUS_THEMES: Record<string, StatusTheme> = {
	Accepted: 'green',
	Available: 'green',
	Succeeded: 'green',
	Declined: 'red',
	Expired: 'red',
	Failed: 'red',
	'Timed Out': 'red',
	Pending: 'amber',
	Deleted: 'gray',
	Revoked: 'gray',
}

const DETAIL_UNITS: Record<string, (value: string) => string> = {
	Size: (value) => formatMemory(Number.parseFloat(value)),
}

// the row title already names these, so the summary carries the value alone
const VALUE_ONLY_LABELS = new Set(['Snapshot', 'Size'])

export function getStatusTheme(status: string): StatusTheme {
	return STATUS_THEMES[status] ?? 'gray'
}

export function formatDetailValue(label: string, value: string): string {
	return (DETAIL_UNITS[label] ?? String)(value)
}

/** One change as a quiet label and the value people scan for. */
export interface SummaryPart {
	label: string
	value: string
}

function getDetailSummary(detail: ActivityDetail): SummaryPart {
	const from = detail.from && formatDetailValue(detail.label, detail.from)
	const to = detail.to && formatDetailValue(detail.label, detail.to)
	if (from && to) return { label: detail.label, value: `${from} → ${to}` }
	if (from) return { label: detail.label, value: from }
	if (to)
		return VALUE_ONLY_LABELS.has(detail.label)
			? { label: '', value: to }
			: { label: detail.label, value: to }
	return { label: `${detail.label} changed`, value: '' }
}

// The sentence already names the resource, so a detail that only repeats it adds nothing.
export function getSummaryDetails(event: ActivityEvent): ActivityDetail[] {
	return event.details.filter(
		(detail) => detail.from || detail.to !== event.resource.label,
	)
}

/** True when an event has an error or a detail to show when it opens. */
export function hasEventDetails(event: ActivityEvent): boolean {
	return Boolean(event.error) || getSummaryDetails(event).length > 0
}

/** Every item an event records, in order. */
export function getEventItems(event: ActivityEvent): SummaryPart[] {
	return getSummaryDetails(event).map(getDetailSummary)
}

/** The change inline when only one exists; multiple changes show their count instead. */
export function getEventSummary(event: ActivityEvent): SummaryPart[] {
	const items = getEventItems(event)
	return items.length === 1 ? items : []
}

export interface SentencePart {
	text: string
	role: 'actor' | 'resource' | null
}

/** Splits a sentence such as "{actor} restarted {resource}" into plain and named parts. */
export function getSentenceParts(event: ActivityEvent): SentencePart[] {
	return event.sentence
		.split(/(\{actor\}|\{resource\})/)
		.filter(Boolean)
		.map((part) => {
			if (part === '{actor}') return { text: event.actor.label, role: 'actor' }
			if (part === '{resource}')
				return { text: event.resource.label, role: 'resource' }
			return { text: part, role: null }
		})
}

/** Back-to-back repeats of one event by one actor on one resource, newest first. */
export interface ActivityCluster {
	key: string
	events: ActivityEvent[]
}

export interface ActivityMonth {
	label: string
	clusters: ActivityCluster[]
}

function clusterKey(event: ActivityEvent): string {
	// the label splits member events, which all sit on the team resource
	return [
		event.event,
		event.actor.label,
		event.initiator?.label,
		event.resource.type,
		event.resource.name,
		event.resource.label,
	].join('|')
}

/** Groups a newest-first feed by month, then into runs of the same event. */
export function groupActivity(events: ActivityEvent[]): ActivityMonth[] {
	const months: ActivityMonth[] = []
	for (const event of events) {
		const label = dayjsLocal(event.occurred_at).format('MMMM YYYY')
		let month = months[months.length - 1]
		if (month?.label !== label) {
			month = { label, clusters: [] }
			months.push(month)
		}

		const key = clusterKey(event)
		const cluster = month.clusters[month.clusters.length - 1]
		if (cluster?.key === key) cluster.events.push(event)
		else month.clusters.push({ key, events: [event] })
	}
	return months
}

const EVENT_TITLES: Record<string, string> = {
	'server.created': __('Server created'),
	'server.create_failed': __('Server creation failed'),
	'server.started': __('Started'),
	'server.start_failed': __('Start failed'),
	'server.stopped': __('Stopped'),
	'server.stop_failed': __('Stop failed'),
	'server.restarted': __('Restarted'),
	'server.restart_failed': __('Restart failed'),
	'server.resized': __('Resized'),
	'server.resize_failed': __('Resize failed'),
	'server.terminated': __('Terminated'),
	'server.terminate_failed': __('Termination failed'),
	'server.renamed': __('Renamed'),
	'server.updated': __('Settings changed'),
	'server.kernel_changed': __('Kernel changed'),
	'server.ssh_keys_changed': __('SSH keys changed'),
	'server.ssh_console_opened': __('SSH console opened'),
	'server.tty_console_opened': __('Console opened'),
	'server.support_access_allowed': __('Support access allowed'),
	'server.support_access_revoked': __('Support access removed'),
	'snapshot.created': __('Snapshot started'),
	'snapshot.available': __('Snapshot ready'),
	'snapshot.failed': __('Snapshot failed'),
	'snapshot.deleted': __('Snapshot deleted'),
	'site.created': __('Site created'),
	'site.claimed': __('Site opened'),
	'site.deleted': __('Site deleted'),
	'site.support_access_allowed': __('Support access allowed'),
	'site.support_access_revoked': __('Support access removed'),
	'site.support_signed_in': __('Support signed in'),
	'domain.created': __('Domain added'),
	'domain.deleted': __('Domain removed'),
	'team.created': __('Team created'),
	'team.renamed': __('Team renamed'),
	'team.logo_changed': __('Logo changed'),
	'team.archived': __('Team archived'),
	'team.suspended': __('Team suspended'),
	'team.active': __('Team reactivated'),
	'team.ownership_transferred': __('Ownership transferred'),
	'team.member_added': __('Member added'),
	'team.member_joined': __('Member joined'),
	'team.member_removed': __('Member removed'),
	'team.member_left': __('Member left'),
	'team.member_changed': __('Access changed'),
	'team.impersonated': __('Support opened the team'),
	'role.created': __('Role created'),
	'role.updated': __('Role changed'),
	'role.deleted': __('Role deleted'),
	'invitation.created': __('Member invited'),
	'invitation.resent': __('Invitation resent'),
	'invitation.accepted': __('Invitation accepted'),
	'invitation.declined': __('Invitation declined'),
	'invitation.revoked': __('Invitation revoked'),
	'invitation.expired': __('Invitation expired'),
	'ssh_key.created': __('SSH key added'),
	'ssh_key.renamed': __('SSH key renamed'),
	'ssh_key.rotated': __('SSH key rotated'),
	'ssh_key.deleted': __('SSH key deleted'),
	'ai.enabled': __('LLM enabled'),
	'ai.key_created': __('API key created'),
	'ai.key_revoked': __('API key revoked'),
	'ai.key_cap_changed': __('Monthly cap changed'),
	'ai.prompt_logging_changed': __('Prompt logging changed'),
	'ai.key_alert_changed': __('Usage alert changed'),
}

const RESOURCE_KINDS: Record<string, string> = {
	server: __('Server'),
	snapshot: __('Snapshot'),
	site: __('Site'),
	domain: __('Domain'),
	team: __('Team'),
	role: __('Role'),
	invitation: __('Invitation'),
	ssh_key: __('SSH key'),
	ai: __('LLM'),
}

export const TEAM_ACTIVITY_TYPES = [
	{ label: __('All types'), value: '' },
	{ label: __('Team'), value: 'team' },
	{ label: __('Members'), value: 'member' },
	{ label: __('Access'), value: 'access' },
	{ label: __('Actions'), value: 'action' },
	{ label: __('Configuration'), value: 'configuration' },
	{ label: __('Sites'), value: 'site' },
	{ label: __('Snapshots'), value: 'snapshot' },
	{ label: __('LLM'), value: 'ai' },
]

const daysAgo = (count: number): string =>
	dayjs().subtract(count, 'day').format('YYYY-MM-DD')

export const ACTIVITY_PERIODS: DateRangePreset[] = [
	{ label: __('Today'), range: () => [daysAgo(0), daysAgo(0)] },
	{ label: __('Last 7 days'), range: () => [daysAgo(6), daysAgo(0)] },
	{ label: __('Last 30 days'), range: () => [daysAgo(29), daysAgo(0)] },
	{ label: __('Last 6 months'), range: () => [daysAgo(182), daysAgo(0)] },
	{ label: __('Last 12 months'), range: () => [daysAgo(364), daysAgo(0)] },
]

/** A short name for what happened, such as "Resize failed". */
export const getEventTitle = (event: ActivityEvent): string =>
	EVENT_TITLES[event.event] ??
	getSentenceParts(event)
		.filter((part) => part.role !== 'actor')
		.map((part) => part.text)
		.join('')
		.trim()

/** What the resource is, such as "Server" or "Member". */
export const getResourceKind = (event: ActivityEvent): string => {
	if (event.event.startsWith('team.member')) return __('Member')
	if (event.event.startsWith('ai.key')) return __('API key')

	return RESOURCE_KINDS[event.event.split('.')[0]] ?? event.resource.type
}

/** The title, or the one setting a settings change turned on or off. */
export const getEventHeadline = (event: ActivityEvent): string => {
	const [detail] = event.details

	if (
		event.event !== 'server.updated' ||
		event.details.length !== 1 ||
		!detail.to
	)
		return getEventTitle(event)

	return `${detail.label} ${formatDetailValue(detail.label, detail.to)}`
}

/** The person who did it, who started it, or how the system did it. */
export const getPersonLabel = (event: ActivityEvent): string => {
	if (event.actor.kind === 'user') return event.actor.label

	return event.initiator?.label ?? (event.actor.label || __('Automatic'))
}

export const isEventFailed = (event: ActivityEvent): boolean =>
	Boolean(event.error) || getStatusTheme(event.status ?? '') === 'red'

export const formatClock = (value: string): string =>
	dayjsLocal(value).format('HH:mm')

export const formatExactTime = (value: string): string =>
	dayjsLocal(value).format('dddd, D MMMM YYYY, HH:mm')

export const formatShortDate = (value: string): string =>
	dayjsLocal(value).format('D MMM')

const getDayTitle = (day: dayjs.Dayjs): string => {
	const today = dayjs().startOf('day')

	if (day.isSame(today)) return __('Today')
	if (day.isSame(today.subtract(1, 'day'))) return __('Yesterday')

	return day.format(
		day.year() === today.year() ? 'dddd, D MMMM' : 'dddd, D MMMM YYYY',
	)
}

export interface ActivityDay {
	key: string
	title: string
	events: ActivityEvent[]
}

/** Splits a newest-first feed into days. */
export const groupByDay = (events: ActivityEvent[]): ActivityDay[] => {
	const days: ActivityDay[] = []

	for (const event of events) {
		const date = dayjsLocal(event.occurred_at).startOf('day')
		const key = date.format('YYYY-MM-DD')
		const day = days[days.length - 1]

		if (day?.key === key) {
			day.events.push(event)
			continue
		}

		days.push({
			key,
			title: getDayTitle(date),
			events: [event],
		})
	}

	return days
}

/** The server an event happened on, when the event is about something else on it. */
export const getEventServerLabel = (event: ActivityEvent): string | null =>
	event.server && event.resource.type !== 'Virtual Machine'
		? event.server.label
		: null
