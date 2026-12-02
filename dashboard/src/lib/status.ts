import type { PaymentAttempt } from '@/types/billing'
import type { VirtualMachine } from '@/types/Infrastructure/VirtualMachine'
import type { ActionStatus } from '@/types/serverCreation'

// The DocType statuses plus Central's own derived display state (see displayStatus).
export type VirtualMachineStatus =
	| NonNullable<VirtualMachine['status']>
	| 'Resizing'
	| 'Sleeping'

export type BadgeTheme = 'green' | 'gray' | 'amber' | 'red' | 'blue' | 'violet'

/** The status to show for a row: a live action's transitional label takes precedence. */
export function displayStatus(server: {
	status?: VirtualMachineStatus
	sleep_state?: VirtualMachine['sleep_state']
	pending_action?: string | null
}): string {
	if (server.pending_action) return server.pending_action
	if (isSleeping(server)) return 'Sleeping'
	return server.status ?? 'Pending'
}

/** A sleeping server reports Stopped. The next request or a start wakes it. */
export function isSleeping(server: {
	status?: VirtualMachineStatus
	sleep_state?: VirtualMachine['sleep_state']
}): boolean {
	return server.status === 'Stopped' && !!server.sleep_state
}

/** Opening the bench or the site wakes a sleeping server, so it opens like a running one. */
export function isAwakeOrSleeping(server: {
	status?: VirtualMachineStatus
	sleep_state?: VirtualMachine['sleep_state']
}): boolean {
	return server.status === 'Running' || isSleeping(server)
}

/** States a stopped server can be powered on from (mirrors central/api/servers.py). */
export const POWER_ON_STATES: VirtualMachineStatus[] = [
	'Stopped',
	'Paused',
	'Failed',
]

export function canStart(status?: VirtualMachineStatus): boolean {
	return status !== undefined && POWER_ON_STATES.includes(status)
}

export function canStop(status?: VirtualMachineStatus): boolean {
	return status === 'Running'
}

export function isTerminated(status?: VirtualMachineStatus): boolean {
	return status === 'Terminated'
}

/** Atlas is setting up or tearing down the VM, so power, open and terminate are not available. */
const UNAVAILABLE_STATES: VirtualMachineStatus[] = [
	'Pending',
	'Provisioning',
	'Deploying',
	'Terminating',
]

export function isUnavailable(status?: VirtualMachineStatus): boolean {
	return status === undefined || UNAVAILABLE_STATES.includes(status)
}

/** A server takes a change (resize, snapshot, terminate) only when set up, not terminated, and idle. */
export function canChange(server: {
	status?: VirtualMachineStatus
	pending_action?: string | null
}): boolean {
	return (
		!server.pending_action &&
		!isUnavailable(server.status) &&
		!isTerminated(server.status)
	)
}

// Invoice status → Badge theme (case-insensitive), keyed by the Invoice DocType's
// status options. Paid is the normal state and stays gray — color is reserved
// for states that need attention.
const INVOICE_THEME: Record<string, BadgeTheme> = {
	paid: 'gray',
	open: 'amber',
	overdue: 'red',
	draft: 'gray',
	waived: 'gray',
	cancelled: 'gray',
}

export function invoiceTheme(status: string | null | undefined): BadgeTheme {
	return INVOICE_THEME[String(status ?? '').toLowerCase()] ?? 'gray'
}

// Subscription account_standing → Badge theme. Current is the normal state and
// stays gray; Past Due/Suspended need attention (amber) — matches PayingForTable's
// inline `statusInfo` check for the same field.
const STANDING_THEME: Record<string, BadgeTheme> = {
	current: 'gray',
	'past due': 'amber',
	suspended: 'amber',
}

export function standingTheme(standing: string | null | undefined): BadgeTheme {
	return STANDING_THEME[String(standing ?? '').toLowerCase()] ?? 'gray'
}

// Payment Attempt status → what a customer calls it, and its Badge theme. Same
// doctrine as invoices: the ordinary outcome is grey and colour is spent only on
// the states worth noticing — in-flight (nobody knows yet) and failed.
const ATTEMPT_DISPLAY: Record<string, { label: string; theme: BadgeTheme }> = {
	captured: { label: 'Paid', theme: 'gray' },
	authorised: { label: 'Authorised', theme: 'amber' },
	initiated: { label: 'Processing', theme: 'amber' },
	failed: { label: 'Failed', theme: 'red' },
	refunded: { label: 'Refunded', theme: 'gray' },
}

export function paymentAttemptDisplay(status: string | null | undefined): {
	label: string
	theme: BadgeTheme
} {
	const key = String(status ?? '').toLowerCase()
	return (
		ATTEMPT_DISPLAY[key] ?? {
			label: String(status ?? 'Unknown'),
			theme: 'gray',
		}
	)
}

export interface AttemptStory {
	/** Newest successful capture. */
	captured: PaymentAttempt | null
	/** Newest attempt still with the gateway (Initiated/Authorised). */
	inFlight: PaymentAttempt | null
	/** Newest refunded attempt. */
	refunded: PaymentAttempt | null
	failed: number
	/** Dunning retries that preceded the capture (all failures when uncaptured). */
	failedBeforeCapture: number
}

export function attemptStory(attempts: PaymentAttempt[]): AttemptStory {
	const sorted = [...attempts].sort((a, b) => b.at.localeCompare(a.at))
	const captured = sorted.find((a) => a.status === 'Captured') ?? null
	const inFlight =
		sorted.find((a) => a.status === 'Initiated' || a.status === 'Authorised') ??
		null
	const refunded = sorted.find((a) => a.status === 'Refunded') ?? null
	const failures = sorted.filter((a) => a.status === 'Failed')
	const failedBeforeCapture = captured
		? failures.filter((a) => a.at.localeCompare(captured.at) < 0).length
		: failures.length
	return {
		captured,
		inFlight,
		refunded,
		failed: failures.length,
		failedBeforeCapture,
	}
}

const CREATION_STAGE: Partial<Record<ActionStatus['status'], number>> = {
	Queued: 0,
	Dispatching: 1,
	Sent: 1,
	'In Progress': 2,
	Succeeded: 3,
}

/** The step a creation is on, from 0. Null once it stopped without succeeding. */
export function getCreationStage(
	status: ActionStatus['status'],
): number | null {
	return CREATION_STAGE[status] ?? null
}
