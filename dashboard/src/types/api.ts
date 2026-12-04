/** central.api.servers.refresh_servers response (the reconcile result). */
export interface RefreshResponse {
	synced: string[]
	/** Atlas instances that couldn't be reached this pass; their mirror is stale. */
	stale: string[]
}

/** central.api.identity.my_teams item. */
/** A console onboarding step that a team stores. Mirrors Team Onboarding Step.step. */
export type OnboardingStepKey = 'invite' | 'billing' | 'start'

export interface Team {
	name: string
	label: string
	/** Public file URL of the team's logo, or null for the initial-letter tint. */
	logo: string | null
	owner: string | null
	role: string | null
	members: number
	created: string | null
	/** The steps the caller still has to answer as owner. Empty for a team they do not own. */
	onboarding: OnboardingStepKey[]
	/** A suspended team is listed so the console can say why it cannot open it. */
	status: 'Active' | 'Suspended'
	/** Set when a System Manager opened the console as this team's owner. */
	is_impersonated?: boolean
	/** A Frappe partner's team: it has a partner code and customers. */
	is_partner: boolean
	/** The team has an Active link to a partner. */
	has_partner: boolean
	/** The partner through which the user reaches this team. The user is not a member. */
	via_partner?: string | null
	/** That partner's team, to go back to. */
	via_partner_team?: string | null
	/** The partner that pays for this team's usage this month. */
	paid_by?: string | null
}

export type MemberStatus = 'Active' | 'Suspended'
export type CapabilityPlane = 'central' | 'atlas' | 'bench'
export type InvitationStatus =
	| 'Pending'
	| 'Accepted'
	| 'Expired'
	| 'Revoked'
	| 'Declined'

export type ResourceType = '*' | 'Server' | 'Site'

export interface TeamMemberRoleAssignment {
	role: string
	resource_type: ResourceType
	resource_name: string | null
}

/** central.api.teams.list_team_members item. */
export interface TeamMemberRow {
	user: string
	full_name: string
	/** The frappe User's profile photo URL, when they've set one. */
	user_image: string | null
	roles: TeamMemberRoleAssignment[]
	status: MemberStatus
	is_owner: boolean
}

/** central.api.teams.list_team_roles item — a role plus the capabilities it grants. */
export interface TeamRoleRow {
	name: string
	role_name: string
	is_system: 0 | 1
	team: string | null
	capabilities: string[]
}

/** Capability document used by the role builder. */
export interface CapabilityInfo {
	name: string
	plane: CapabilityPlane
	resource: string
	description: string
}

/** central.api.servers.registry response. */
export interface TeamRegistry {
	team: string
	servers: {
		name: string
		resource_id: string
		title: string
		region: string
	}[]
	sites: {
		name: string
		subdomain: string
		region: string
		server: string | null
	}[]
}

/** Team Invitation document shown in the manager view. */
export interface InvitationRow {
	name: string
	email: string
	role: string
	resource_type: ResourceType
	resource_name: string | null
	status: InvitationStatus
	invited_by: string | null
	expires_on: string | null
	accepted_by: string | null
	accepted_at: string | null
	creation: string
}

/** central.api.identity.my_invitations item (the invitee's inbox). */
export interface MyInvitation {
	name: string
	team: string
	team_name: string
	role: string
	/** The role's display name; a custom role's `role` is an opaque record name. */
	role_name: string
	invited_by: string | null
	expires_on: string | null
	creation: string
}

/** An invitation as the join page reads it by its emailed token. */
export interface InvitationSummary {
	name: string
	email: string
	status: 'Pending' | 'Accepted' | 'Expired' | 'Revoked' | 'Declined'
	team_name: string
	invited_by: string
	role: string
	expires_on: string
	has_account: boolean
}

/** What a partner's staff can do in the customer team. */
export type PartnerRole = 'Viewer' | 'Developer'

/** Who pays the customer team's usage. Partner Requested waits for the partner to accept. */
export type PartnerPayer = 'Customer' | 'Partner Requested' | 'Partner'

/** The link between a partner team and a customer team (central Partner Link). */
export interface PartnerLink {
	name: string
	status: 'Active' | 'Ended'
	role: PartnerRole
	payer: PartnerPayer
	/** The first day the partner pays. A change takes effect on the 1st of a month. */
	partner_pays_from: string | null
	/** The last day the partner pays, after a stop. */
	partner_pays_until: string | null
	/** The currency the partner pays in. On the customer side and the Customer page. */
	partner_currency?: string
	reference: string | null
	linked_on: string
	ended_on: string | null
	partner_team: string
	partner_name: string
	partner_logo: string | null
	customer_team: string
	customer_name: string
	customer_logo: string | null
	customer_email: string
	/** The partner's monthly limit on the whole customer team while the partner pays, before
	 *  tax, in the partner's currency. 0 is none. */
	spending_limit: number
	/** The customer's monthly budget for the servers partner staff add while the customer pays,
	 *  before tax, in the customer's currency. 0 is none. */
	partner_budget: number
	/** The run rate that today's limit counts. Only on the customer side and the Customer page. */
	spending_limit_used?: number
	/** The currency the servers are priced in, which the run rate is in. Only on the customer side. */
	spending_limit_currency?: string
	/** The customer team's own currency: the budget's. On the customer side and the Customer page. */
	customer_currency?: string
	/** Whom the customer contacts at the partner: its owner, null when it has none. Only on the customer side. */
	partner_contact?: { name: string; email: string } | null
}

export type PartnerRequestType = 'Developer Access' | 'Budget'

/** A partner's request for Developer access or a budget, which the customer answers. */
export interface PartnerRequest {
	name: string
	partner_link: string
	request_type: PartnerRequestType
	status: 'Open' | 'Approved' | 'Declined' | 'Withdrawn'
	/** For a budget: the monthly limit asked for. */
	amount: number
	/** For an approved budget: the monthly limit the customer set. */
	approved_amount: number
	reason: string
	requested_by: string
	requested_on: string
	answered_by: string | null
	answered_on: string | null
}

/** One server of a customer, as its partner sees it. */
export interface CustomerServer {
	name: string
	plan: string | null
	/** The server's committed monthly rate, before tax. */
	amount: number
	status: string
	region: string
	sites: string[]
}

export type PaymentHealth = 'OK' | 'Needs attention' | 'No payment method'

/** One customer, for its partner's Customer page. The partner gets no billing details. */
export interface CustomerSummary extends PartnerLink {
	/** The currency of the team that pays: amounts, rates and the limit are in it. */
	currency: string
	mrr: number
	servers: CustomerServer[]
	consumption: {
		period_end: string
		so_far: number
		forecast: number
		breakdown: { label: string; amount: number }[]
	}
	invoices: {
		name: string
		period_start: string
		period_end: string
		subtotal: number
		currency: string
		status: string
	}[]
	/** Only while the customer pays. */
	payment?: { method_type: string | null; health: PaymentHealth }
	spending_limit_used: number
	/** Whether the caller can open the customer's team. */
	can_open: boolean
	requests: PartnerRequest[]
}

/** A customer link as the partner's Customers page shows it. */
export interface CustomerLink extends PartnerLink {
	currency: string | null
	mrr: number | null
	server_count: number | null
	/** Whether the caller can open the customer's team. */
	can_open: boolean
}

/** The partner team's code, the currency it pays in, and its customer links. */
export interface TeamCustomers {
	partner_code: string | null
	currency: string
	customers: CustomerLink[]
}

/** The partner that a code names, before the customer adds it. */
export interface PartnerPreview {
	partner_name: string
	partner_logo: string | null
}

/** A team that can become the partner's team: Active, owned by the viewer, not a partner yet. */
export interface RegistrableTeam {
	name: string
	team_name: string
}

/** The partner registration behind a link from Frappe Connect. */
export interface PartnerRegistrationSummary {
	partner_name: string
	owner_email: string
	status: 'Pending' | 'Completed'
	has_account: boolean
	teams: RegistrableTeam[]
}

/** One bundled resource in a plan (central Plan Includes). */
export interface PlanInclude {
	resource_type: 'Compute' | 'Memory' | 'Disk' | 'Transfer' | 'IP' | 'Snapshot'
	quantity: number
	unit: string
}

/** An eligible plan from the billing catalog, priced for the team's currency
 *  on the chosen region.
 *  (central.billing.api.dashboard.catalog.get_eligible_plans) */
export interface Plan {
	plan: string
	title: string
	sub_category: string
	billing_cycle: 'Monthly' | 'Annual'
	currency: string
	cluster: string | null
	rate: number
	includes: PlanInclude[]
}

/** get_eligible_plans response: the offered menu plus the trust-tier headroom
 *  (spend cap minus current run-rate) that shaped it. `plans` is grouped by
 *  sub-category — keys in canonical order, rows cheapest-first, unset sub-category
 *  folded into "General"; a forbidden cluster yields an empty map. */
export interface ProvisionablePlans {
	image_id?: string
	team: string
	cluster: string | null
	currency: string
	tier: string | null
	max_spend: number
	current_spend: number
	/** Remaining headroom in the team's currency: a plan is offered only if it fits. */
	available: number
	spend_limit_enforced: boolean
	/** The monthly transfer every server includes, from Central Settings. */
	included_transfer_gb: number
	plans: Record<string, Plan[]>
	/** Per-resource component rates for "design your own" (#79). Empty when a
	 *  component isn't priced for the team's currency — composed configs not offered. */
	rate_card: RateCard
	/** Optimisation-profile bounds the slider snaps + clamps to (#81). */
	profiles: Profile[]
	/** The region's live provisioning capacity — narrows the menu and caps the slider. */
	capacity: Capacity
}

/** The largest single VM a region can seat right now (Atlas capacity API). */
export interface LargestVm {
	vcpus: number
	memory_megabytes: number
	disk_gigabytes: number
}

/** Live-capacity summary for the create-server menu (get_eligible_plans). */
export interface Capacity {
	/** Whether live capacity narrowed this menu. Capacity is never gated today. */
	gated: boolean
	/** Whether the region can seat any new VM right now — False → show "region is full". */
	available: boolean
	/** The winning host has an unreported axis → `largest_vm` is sentinel, size unknown. */
	unmeasured: boolean
	/** The biggest placeable shape — the composed slider's hard ceiling. Null when ungated
	 *  or when the region has no room at all. */
	largest_vm: LargestVm | null
}

/** The per-resource rate card: `{ Compute: { rate, unit }, … }`. */
export type RateCard = Partial<
	Record<'Compute' | 'Memory' | 'Disk', { rate: number; unit: string }>
>

/** A compute optimisation profile's runtime bounds (Plan Sub-Category, #81). */
export interface Profile {
	sub_category: string
	/** GB RAM per vCPU: RAM = vCPU × ram_ratio. */
	ram_ratio: number
	/** Allowed vCPU values the slider snaps to. */
	vcpu_steps: number[]
	/** Allowed storage values (GB) the slider snaps to, within [disk_min, disk_max]. */
	disk_steps: number[]
	disk_min: number
	disk_max: number
}

/** A design-your-own composition: quantity per compute primitive. */
export interface ComposedConfig {
	sub_category: string
	vcpus: number
	memory_gb: number
	disk_gb: number
}

export interface TrialSiteState {
	name: string
	status: string
	url: string | null
	ready: boolean
	claimed: boolean
	login_url: string | null
	login_pending: boolean
}

/** The owner's open free trial, which a new signup offers before it asks for another site. */
export interface OpenTrial {
	state: 'Active' | 'Ended' | 'Setting up'
	product: string | null
	product_title: string
	/** The Product's logo, or null for a plain Frappe Cloud trial. */
	product_logo?: string | null
	/** Absent while the site is still being set up. */
	site?: string
	server?: string
	address?: string
	url?: string
	ends_on?: string | null
	deletes_on?: string | null
}

/** A Pilot task's state while it installs an app on a trial site. */
export type AppInstallStatus =
	| 'queued'
	| 'running'
	| 'success'
	| 'failed'
	| 'killed'

/** The install that `install_trial_app` started: the bench's name for the site and its task. */
export interface TrialAppInstall {
	site: string
	task_id: string | null
	status: AppInstallStatus
}

export interface TrialAppInstallProgress {
	/** `unreachable`: the site did not answer this poll, so the page asks again. */
	status: AppInstallStatus | 'unreachable'
	/** Tasks ahead of this one on the server while it is queued. */
	queue_position: number | null
	started_at: string | null
	/** Customer copy for a failed install. The reason is on the Site for operators. */
	error: string | null
}

/** The milestone a new site is working towards, as Central reads it. */
export type SetupPhase = 'booking' | 'server' | 'app' | 'signing' | 'failed'

export interface SetupJourney {
	phase: SetupPhase
	subdomain: string | null
	domain: string | null
	region: {
		title: string | null
		country_code: string | null
		/** Read with `hasMapCoords`: a region without coordinates reports 0/0. */
		latitude?: number
		longitude?: number
	}
	started_at: string | null
	/** The median wait of recent trials in the region, or null with too few of them. */
	eta_seconds: number | null
	/** The creation request's name, which support can look up. */
	reference: string | null
}

export interface TrialOnboardingStatus {
	site: TrialSiteState | null
	creation: {
		action: string
		status: string
		title: string
		error: { message: string } | null
	} | null
	journey: SetupJourney | null
	/** Whether a new site of this product would be free. A team that pays buys its servers. */
	is_free_trial: boolean
}
