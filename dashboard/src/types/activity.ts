/** One normalized event from `central.api.activity`. */

export type ActivityCategory =
	| 'action'
	| 'configuration'
	| 'snapshot'
	| 'site'
	| 'team'
	| 'member'
	| 'access'
	| 'ai'

export interface ActivityActor {
	/** A member's user ID; null for Frappe Cloud and for the system. */
	id: string | null
	label: string
	kind: 'user' | 'system'
	image?: string | null
}

export interface ActivityDetail {
	label: string
	/** Null when the value is new (created) or too large to diff. */
	from: string | null
	/** Null when the value was cleared or the change is summarized. */
	to: string | null
}

export interface ActivityResource {
	type: string
	name: string
	label: string
}

/** The server an event belongs to; `id` is its resource ID. */
export interface ActivityServer {
	id: string
	label: string
}

export interface ActivityEvent {
	id: string
	cursor: string
	event: string
	category: ActivityCategory
	occurred_at: string
	actor: ActivityActor
	/** Translated; `{actor}` and `{resource}` mark the names to emphasise. */
	sentence: string
	/** Who initiated an event that has no actor, such as a snapshot reported ready. */
	initiator: ActivityActor | null
	resource: ActivityResource
	server: ActivityServer | null
	status: string | null
	details: ActivityDetail[]
	error: string | null
}

export interface ActivityPage {
	events: ActivityEvent[]
	next_cursor: string | null
}
