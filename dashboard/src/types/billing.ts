// Response/row shapes for the billing dashboard endpoints
// (central.billing.api.dashboard.*). The backend serializes money as MAJOR-unit
// numbers plus an ISO `currency` (ADR 0003 keeps minor units server-side only),
// so every amount here is a major-unit `number` the UI formats but never maths on.

export type Currency = string

/** get_team_overview — the team billing header. */
export interface TeamOverview {
	team: string
	tier: string | null
	max_spend: number
	standing: string
	resources: number
	clusters: number
	currency: Currency
}

/** One projected/charged line on the forecast or an invoice. Shaped by the
 *  server's `_describe_line`: `item` is the human title, `detail` spells out what
 *  drove the charge. Currency lives on the parent (forecast/invoice), not the row. */
export interface BillingLine {
	item: string
	detail?: string | null
	kind?: 'Plan' | 'Overage' | (string & {})
	resource_type?: string | null
	plan?: string | null
	subscription_resource?: string | null
	days?: number | null
	hours?: number | null
	quantity?: number
	rate?: number
	unit?: string | null
	amount: number
	/** Whether the quantity was observed or inferred (projection/basis.py). A stored
	 *  invoice line is always Measured by the time it is issued. */
	basis?: 'Measured' | 'Estimated' | 'Assumed' | (string & {})
	/** The machine this line was billed for — set on plan lines only. */
	server?: string | null
	/** Its technical id (what the Virtual Machine is named by), for support and logs. */
	server_id?: string | null
	/** Which Project this line's resource is tagged into, for the cost breakdown —
	 *  set only when the resource is tagged into an enabled Project; null/empty for
	 *  untagged lines. Purely a display grouping: every line lands on the team's
	 *  one consolidated invoice regardless. */
	project?: string | null
	project_title?: string | null
}

/** get_forecast — current-cycle projection vs wallet. */
export interface Forecast {
	/** The first day the next invoice bills: the 1st, or the day after a cut. It is the 1st when the month is already invoiced (`is_month_billed`). */
	period_start: string
	period_end: string
	/** True when invoices already bill every day of the month, so nothing is left to forecast. */
	is_month_billed: boolean
	projected_total: number
	subtotal: number
	/** What this month's live invoices, such as a cut, already billed before tax. */
	invoiced_subtotal: number
	tax_amount: number
	tax_type: string | null
	/** The GST named as invoices name it, e.g. "IGST 18%"; null when no GST applies. */
	tax_label: string | null
	/** What follows the tax-inclusive total, e.g. "incl. IGST 18%" or "SEZ supply, no GST". */
	tax_note: string | null
	/** The note for the off-session limit, from the team's tax today; null when not taxed. */
	limit_tax_note: string | null
	credit_balance: number
	/** What is collected after TDS; the shortfall is part of it. */
	expected_collection: number
	/** What invoices not issued yet collect after TDS. They open before this cycle's invoice and use the wallet first. */
	unissued_collection: number
	/** Each invoice not issued yet, in the order it opens: what it collects after TDS, and its tax. */
	unissued_drafts: { collectable: number; gst: number }[]
	/** What the card or UPI pays after the wallet, drawn as the bills draw it, for the invoices not issued yet and this cycle's invoice. */
	shortfall: number
	days_remaining: number
	currency: Currency
	credit_alert: boolean
	line_items: BillingLine[]
	/** Already owed: a locked rate over elapsed days, a landed rollup. */
	measured: number
	/** Inferred, because the period has not happened yet. */
	estimated: number
	/** True when any part of the projection is inferred — the UI must not render a
	 *  bare total when it is. */
	has_estimates: boolean
	/** Last month's billed total, so the projection reads as a change. Null when
	 *  the team was not billed that month — there is nothing to compare against. */
	previous_total: number | null
	previous_label: string | null
}

/** get_next_payment — the next debit and anything the team's state says will stop it. */
export interface PaymentBlocker {
	code: string
	title: string
	fix: string | null
}

export interface ChargingMethod {
	label: string | null
	method_type: string | null
	card_network: string | null
	ceiling: number | null
}

export interface NextPayment {
	currency: Currency
	amount: number
	/** The tax the amount includes, e.g. "incl. IGST 18%" or "SEZ supply, no GST". */
	tax_note: string | null
	charge_on: string | null
	invoice: string | null
	period_end: string | null
	collection_mode: string | null
	method: ChargingMethod | null
	/** Empty blockers is not a promise of success — only that nothing decides otherwise. */
	will_auto_charge: boolean
	/** The team pays by hand or is asked to choose: nothing is charged automatically. */
	debit_held: boolean
	blockers: PaymentBlocker[]
	/**
	 * Set once the open invoice is charged or its payment date has passed. At most one is set,
	 * except that an overdue invoice with a payment in progress also has `suspends_on`.
	 */
	payment_in_progress_since: string | null
	next_retry_on: string | null
	suspends_on: string | null
	suspended_since: string | null
}

export interface PredebitNotice {
	queued_at: string
	invoice: string | null
	subject: string | null
	status: string | null
}

export interface DunningStage {
	date: string
	stage: string
	day: number
}

export interface PaymentSchedule extends NextPayment {
	notices: PredebitNotice[]
	if_unpaid: DunningStage[]
}

/** get_cycle_costs — what the team is paying for this cycle, per subject. */
export interface CycleUsage {
	used: number
	allowance: number
	unit: string | null
	over: boolean
}

export interface CycleCostItem {
	resource_id: string
	title: string
	plan: string | null
	cluster: string | null
	is_service: boolean
	amount: number
	currency: Currency
	usage: CycleUsage | null
}

export interface CycleCosts {
	currency: Currency
	items: CycleCostItem[]
	total: number
}

/** One rung of the trust-tier ladder (customer-facing: Spending Limits). */
export interface TierLevel {
	tier: string
	sequence: number
	max_spend: number | null
	max_resource_count: number | null
	min_paid_invoices: number | null
	min_cumulative_paid: number | null
}

/** get_trust_tier — current rung, next rung, and the full ladder (`all_levels`). */
export interface TrustTier {
	team: string
	currency: Currency
	current: TierLevel | null
	next: TierLevel | null
	is_top_tier: boolean
	/** The limit the server-create check uses, with any manual override. */
	spending_limit: number
	/** Monthly cost before tax of everything running now. */
	running_monthly: number
	progress: {
		resources_used: number
		/** Months in which the team paid an invoice of more than 0. */
		paid_months: number
		cumulative_paid: number
		first_paid_at: string | null
		last_paid_invoice_amount: number
	}
	all_levels: (TierLevel | null)[]
}

/** get_credit_balance — wallet balance. */
export interface CreditBalance {
	balance: number
	currency: Currency
	/** Promotional credit still on a clock, soonest expiry first. */
	expiring: ExpiringCredit[]
}

/** One promotional grant with time left on it. Purchased credit never expires. */
export interface ExpiringCredit {
	amount: number
	expires_on: string
	ledger_entry: string
}

/** credit_ledger row — append-only wallet movement (ADR 0006). */
export interface CreditLedgerEntry {
	name: string
	entry_type: 'Credit' | 'Debit'
	amount: number
	/** GST paid on top of a top-up; it later pays invoice GST. */
	tax_amount: number
	/** That GST named, e.g. "IGST 18%"; null when the entry has none. */
	tax_label: string | null
	/** A top-up booked in the accounting system, so its receipt can be downloaded. */
	has_receipt: boolean
	running_balance: number
	currency: Currency
	note: string | null
	created_at: string | null
	reference_type: string | null
	reference_name: string | null
}

// Mirrors the Invoice DocType's status Select options — keep in sync with
// central/billing/doctype/invoice/invoice.json.
export type InvoiceStatus =
	| 'Outstanding'
	| 'Paid'
	| 'Overdue'
	| 'Waived'
	| 'Cancelled'

/** list_invoices row — summary only. */
export interface InvoiceSummary {
	name: string
	period_start: string
	period_end: string
	status: InvoiceStatus
	invoice_type: string
	total: number
	amount_paid: number
	/** What is still to collect: the total less TDS and the credit drawn. */
	expected_collection: number
	currency: Currency
	due_date: string | null
	/** Issued in the accounting system, so its PDF can be downloaded. */
	has_pdf: boolean
	/** The tax the total includes, e.g. "incl. IGST 18%" or "SEZ supply, no GST". */
	tax_note: string | null
}

/** One event in an invoice's lifecycle timeline (issued → credits → payment → settled). */
export interface InvoiceActivity {
	at: string | null
	kind: 'issued' | 'credit' | 'payment' | 'paid'
	title: string
	detail: string | null
	amount: number
	currency: Currency
	theme: 'gray' | 'blue' | 'green' | 'red' | 'amber'
}

/** get_invoice — one invoice with line items, tax block, and activity. */
export interface InvoiceDetail {
	name: string
	team: string
	status: InvoiceStatus
	invoice_type: string
	period_start: string
	period_end: string
	currency: Currency
	subtotal: number
	output_tax_type: string | null
	output_tax_rate: number | null
	output_tax_amount: number
	zero_rating_reason: string | null
	/** The invoice's GST, e.g. "IGST 18%" or "No GST (SEZ)"; null when none applies. */
	tax_label: string | null
	/** Why a zero-rated invoice carries no tax, in words. */
	tax_reason: string | null
	total: number
	credit_applied: number
	/** GST paid with the top-ups the credit came from, so not charged again. */
	advance_tax_applied: number
	expected_collection: number
	amount_paid: number
	due_date: string | null
	/** Why the invoice cannot be paid yet. */
	hold_reason: string | null
	/** Collection has started, so the invoice can be paid. */
	is_issued: boolean
	/** A charge is in flight (or captured, awaiting the settlement webhook). */
	payment_in_progress: boolean
	/** The method that settled a Paid invoice (from the capturing attempt). */
	paid_with: { label: string; method_type: string } | null
	items: BillingLine[]
	/** The days an incident waiver took off this invoice, one row for each waiver and service. */
	waivers: InvoiceWaiver[]
	activity: InvoiceActivity[]
}

/** A waiver an invoice applied: the plan price and usage of these days are not billed. */
export interface InvoiceWaiver {
	service: string
	from_date: string
	to_date: string
	/** What the waived days take off the plan price, in the invoice currency. Waived usage is not in it. */
	plan_price_waived: number
	reason: string
}

/** list_subscriptions row — per-server plan. */
export interface SubscriptionRow {
	name: string
	/** What metering keys on: the Virtual Machine for a server, the synthesized subject for a
	 *  team-level service. Joins a row to what it has cost this cycle. */
	resource_id: string | null
	/** Friendly server name (VirtualMachine.title), e.g. "atlas-web-01". */
	server: string | null
	/** Virtual-Machine-backed = a real server; false = a team-level metered service. */
	has_server: boolean
	/** Virtual Machine gateway URL for the "Open server" action. */
	gateway_url: string | null
	plan: string
	/** Human plan name (Plan.title), e.g. "Business". */
	plan_title: string | null
	cluster: string | null
	/** Human region label, e.g. "Mumbai, India (AWS)". */
	region: string | null
	billing_cycle: string
	account_standing: string
	/** The VM's operational state (Running/Stopped/Paused/Terminated/…) from the Virtual Machine. */
	status: string | null
	/** 0 when billing is paused. */
	enabled: boolean | number
	/** Resolved monthly price for the team's currency + region. */
	monthly_rate: number | null
	currency: string
	/** Project this resource is tagged into, for the cost breakdown; null = untagged. */
	project: string | null
	project_title: string | null
}

/** list_projects row — a team-defined cost-breakdown tag (ARCHITECTURE.md). A
 *  team's subscriptions tagged into the same Project show grouped under it on the
 *  invoice/forecast line-item breakdown — the team still gets exactly one
 *  consolidated invoice; a Project changes nothing about how it's billed. */
export interface Project {
	name: string
	title: string
	enabled: boolean | number
	/** How many of the team's active subscriptions are currently tagged into it. */
	resource_count: number
	/** Account standing of the subscription(s) tagged into it — null only when
	 *  nothing has been tagged into it yet. */
	standing: string | null
	/** Allowed committed monthly run-rate for resources tagged into this project.
	 *  0/unset = unlimited. Tagging a NEW resource that would push the project's
	 *  committed_run_rate over this limit is rejected server-side; it never stops
	 *  resources already tagged in. */
	spending_limit: number
	/** The project's current committed monthly run-rate from its tagged resources. */
	committed_run_rate: number
}

export type PaymentMethodType = 'Card' | 'UPI Autopay' | (string & {})

/** list_payment_methods row — display fields only; gateway secrets never returned. */
export interface PaymentMethod {
	name: string
	method_type: PaymentMethodType
	status: string
	display_label: string | null
	is_default: boolean | number
	priority: number
	reauth_required: boolean | number
	expiry_month: number | null
	expiry_year: number | null
	/** Mandate ceiling — what the bank will let us debit in one go. */
	mandate_max_amount?: number | null
	mandate_currency?: string | null
}

/** A card network or payment scheme whose mark a tile shows. */
export type PaymentNetwork = 'visa' | 'mastercard' | 'rupay' | 'diners' | 'upi'

/** get_payment_method_options — what the team may add, resolved from its currency. */
/** One tile on a payment surface. The customer picks an instrument and the
 *  instrument picks the gateway (ADR 0029). The customer picks a tile and never
 *  types the card network: the gateway reports the network when the setup is confirmed.
 *  Recharge and auto-pay setup return different lists. */
export interface PaymentInstrument {
	/** Unique per tile: two card tiles can show when a network goes to another gateway. */
	key: string
	instrument: 'Card' | 'UPI' | 'UPI Autopay' | 'Netbanking' | (string & {})
	label: string
	description: string
	gateway: string
	adapter_key: 'Stripe' | 'Razorpay' | (string & {})
	/** The networks the tile's rail accepts, shown as marks on the tile. */
	networks: PaymentNetwork[]
	/** Which surface offered it: 'recharge' pays once, 'mandate' is saved. */
	surface: 'recharge' | 'mandate' | (string & {})
}

export interface PaymentMethodOptions {
	gateway: string | null
	adapter_key: 'Stripe' | 'Razorpay' | (string & {})
	currency: Currency
	instruments: PaymentInstrument[]
	/** What no tile on this surface can do — e.g. cards no rail will hold a mandate on. */
	note?: string | null
	methods: PaymentMethodType[]
	allow_upi: boolean
	upi_block_reason: string | null
	/** The most a new UPI Autopay mandate can be registered for. */
	upi_limit: number | null
	/** Whether the customer can set a UPI Autopay limit below `upi_limit`. */
	can_choose_upi_limit: boolean
	/** The team's last invoice total, to warn when a chosen UPI limit is below it. */
	upi_last_invoice: number | null
	/** Stripe only — publishable key for Elements; never the secret key. */
	publishable_key?: string | null
}

/** get_billing_profile — stored profile fields plus the derived setup state the
 *  dashboard gates on. Extra stored fields (gstin, address, …) ride along. */
export interface BillingProfile {
	team: string
	currency?: Currency
	legal_name?: string | null
	email?: string | null
	phone?: string | null
	gstin?: string | null
	/** As the GST portal last reported it; blank until checked. */
	gst_status?: GstStatus | null
	gst_category?: string | null
	gst_status_checked_at?: string | null
	address_line1?: string | null
	address_line2?: string | null
	city?: string | null
	state?: string | null
	country?: string | null
	pincode?: string | null
	// Derived (the gate fields):
	complete: boolean
	missing: string[]
	missing_labels?: string[]
	currency_locked: boolean
	supported_currencies: Currency[]
	/** GSTIN on file but not Active: invoices go out as unregistered. */
	gst_lapsed?: boolean
	/** An Indian profile with no state: GST is charged as IGST until one is set. */
	gst_state_missing?: boolean
	/** The GST rate charged as IGST while the state is missing. */
	igst_rate?: number | null
	/** What a blank legal name in the edit form starts from: the team owner's name. */
	suggested_legal_name?: string | null
	/** A new server needs a payment method first: no credit covers it. */
	payment_method_required?: boolean
	/** What the team's first payment method adds, while the owner has not had it. */
	welcome_credit?: WelcomeCredit | null
	/** The team's open free trial, which its first payment method converts. */
	open_trial?: TeamOpenTrial | null
}

export interface TeamOpenTrial {
	state: 'Active' | 'Ended'
	/** Null when the caller cannot view the server. */
	server: string | null
	/** The Site's name. Null when the caller cannot view the server. */
	site: string | null
	/** The day an Ended trial's server is deleted. */
	deletes_on: string | null
	/** Null for a plain Frappe Cloud trial. */
	product: string | null
	product_title: string
	plan: TrialPlan | null
}

export interface WelcomeCredit {
	amount: number
	currency: Currency
	validity_days: number
}

export type GstStatus =
	| 'Active'
	| 'Inactive'
	| 'Suspended'
	| 'Cancelled'
	| 'Invalid'

/** get_billing_geo — dropdown feeds for the address form. */
export interface BillingGeo {
	countries: string[]
	india_states: { value: string; label: string }[]
}

/** get_billing_settings — alert thresholds. */
export interface BillingSettings {
	team: string
	min_balance: number
	spend_alert_threshold: number
	/** Day of the month, 1 to 10, the card is charged on for the closed month. */
	payment_day: number
	/** Changes to the payment day the team can still make this billing cycle. */
	payment_day_changes_left: number
	/** The latest day of the month a team can pick as its payment day. */
	last_payment_day: number
	/** Changes to the payment day a team can make in one billing cycle. */
	payment_day_changes_per_cycle: number
	/** Day of the month on which a team with an unpaid invoice is suspended. */
	suspension_day: number
	/** The last payment day that still gets interval retries. A later day gets one retry. */
	last_payment_day_with_retries: number
}

/** One group of the team's invoices in get_billing_standing. Amount and currency are null without `billing:view`. */
export interface InvoiceGroup {
	count: number
	amount: number | null
	currency: string | null
	suspends_on: string | null
}

/** get_billing_standing — the app-wide banner feed: overdue invoices, and invoices held for billing details. */
export interface BillingStanding {
	overdue: InvoiceGroup | null
	held: InvoiceGroup | null
}

/** get_collection_status — collection mode + the "Action Required" banner feed (ADR 0005). */
export interface CollectionStatus {
	mode?: string
	collection_mode?: string
	/** Networks no rail will auto-charge — shown before the customer picks how to pay. */
	mandate_gap_note?: string | null
	action_required: boolean
	/** "Automatic" (Prepaid or Auto Charge) or "Manual"; null while Action Required. */
	choice: 'Automatic' | 'Manual' | null
	/** The method charged first when the wallet is short; null when none is saved. */
	charged_method: string | null
	/** Whether the team may pick "Pay each invoice yourself" (INR only). */
	manual_offered: boolean
	reason: string | null
	/** Most the team's card or UPI may be charged automatically; null when nothing caps it. */
	threshold: number | null
	projected_total: number
	/** The tax the projected total includes, e.g. "incl. IGST 18%". */
	tax_note: string | null
	/** The tax the amounts the limit caps include, e.g. "incl. IGST 18%"; null for a team not taxed. */
	limit_tax_note: string | null
	wallet_balance: number
	shortfall: number
	currency: Currency
	/** What to add to the wallet before the next payment date; null when the card or UPI can pay. */
	top_up_due: TopUpDue | null
}

/** A top-up the card or UPI limit makes necessary before the payment date (INR only). */
export interface TopUpDue {
	/** Credit that lets the wallet pay the whole bill, rounded up to ₹100. */
	amount: number
	/** What that credit costs with GST on top; equal to `amount` when no GST applies. */
	amount_with_gst: number
	/** ISO payment date. */
	date: string
	/** Most the card or UPI may pay automatically; 0 when none is saved. */
	limit: number
	has_method: boolean
	/** Part of the credit's GST pays for earlier purchased credit that had none, so it is more than the gap. */
	includes_earlier_gst: boolean
	/** As the reminder email shows them; `amount_with_gst` and `tax_label` are null with no GST, `limit` with no method. */
	labels: {
		amount: string
		amount_with_gst: string | null
		/** The GST it includes, e.g. "IGST 18%" or "CGST 9% + SGST 9%". */
		tax_label: string | null
		payment_date: string
		limit: string | null
		/** The tax the amounts the limit caps include; null with no limit or no GST. */
		limit_tax_note: string | null
	}
}

export type NotificationCategory =
	| 'Billing'
	| 'Server'
	| 'Services'
	| 'Team'
	| 'Trial'
export type NotificationSeverity = 'Info' | 'Success' | 'Warning' | 'Error'

/** A Team Notification — one item in the console's unified in-app feed. */
export interface TeamNotification {
	name: string
	category: NotificationCategory
	event_type: string | null
	severity: NotificationSeverity
	title: string
	message: string | null
	reference_doctype: string | null
	reference_name: string | null
	action_label: string | null
	action_route: string | null
	is_read: 0 | 1
	read_at: string | null
	creation: string
}

/** list_notifications response — one page, plus the live unread count. */
export interface NotificationFeed {
	items: TeamNotification[]
	unread: number
	has_next_page: boolean
}

export type NotificationFrequency = 'Instant' | 'Daily' | 'Weekly'

export interface NotificationPreference {
	category: NotificationCategory
	email_enabled: boolean | number
	in_app_enabled: boolean | number
	frequency: NotificationFrequency
	events: { event_type: string; email_enabled: number }[]
}

export interface NotificationCatalogEvent {
	event_type: string
	title: string
	severity: NotificationSeverity
	is_critical: 0 | 1
}

/** get_user_preferences: saved rows plus the events each category holds. */
export interface UserNotificationPreferences {
	time_zone: string
	digest_hour: number
	is_team_owner: boolean
	preferences: NotificationPreference[]
	catalog: {
		category: NotificationCategory
		label: string
		events: NotificationCatalogEvent[]
	}[]
}

/** get_spend_history — the period-ranged reads behind Billing → Reports. */
export interface SpendMonth {
	month: string
	label: string
	total: number
	/** Spend before tax, which the spend limit is compared with. */
	subtotal: number
	paid: number
	currency: Currency
}

export interface SpendSlice {
	label: string
	amount: number
}

export interface SpendHistory {
	currency: Currency
	from_date: string
	months: SpendMonth[]
	by_product: SpendSlice[]
	by_region: SpendSlice[]
	total: number
	invoice_count: number
}

export interface StatementRow {
	invoice: string
	period_start: string
	period_end: string
	status: InvoiceStatus
	due_date: string | null
	is_issued: boolean
	total: number
	tax: number
	credit_applied: number
	amount_paid: number
}

export interface Statement {
	currency: Currency
	from_date: string
	to_date: string
	opening_outstanding: number
	charged: number
	settled_by_credits: number
	settled_by_payment: number
	closing_outstanding: number
	rows: StatementRow[]
}

export interface TaxBucket {
	tax_type: string
	taxable: number
	tax: number
	invoices: number
}

export interface TaxSummary {
	currency: Currency
	from_date: string
	to_date: string
	by_type: TaxBucket[]
	total_tax: number
	total_withheld: number
	/** Central's own rating, not the statutory document (ADR 0019). */
	is_working_paper: boolean
}

/** list_credit_transfers row: paid credit moving between two teams. */
export interface CreditTransferRow {
	name: string
	team: string
	to_team: string
	team_title: string | null
	/** True when the current team sends the credit. */
	is_outgoing: boolean
	amount: number
	currency: Currency
	status: 'Pending' | 'On Hold' | 'Awaiting Approval' | 'Completed' | 'Rejected'
	/** Null for the team that receives the credit. */
	reason: string | null
	/** Either team can object until this time. */
	objection_deadline: string
	objection: string | null
	creation: string
}

/** list_credit_transfers: the team's transfers and the paid credit it can still send. */
export interface CreditTransfers {
	transfers: CreditTransferRow[]
	transferable: number
	/** Paid credit that stays, because only credit pays for the team's servers and services. */
	needed_by_servers: number
	currency: Currency
	/** Transfers of this amount or more wait for approval from support. */
	approval_limit: number
}

export interface RefundRow {
	name: string
	invoice: string | null
	amount: number
	currency: Currency
	destination: 'Source' | 'Wallet' | (string & {})
	status: 'Initiated' | 'Completed' | 'Failed' | (string & {})
	reason: string | null
	/** The provider's refund id — NOT a bank-traceable ARN. */
	gateway_reference: string | null
	created_at: string
	completed_at: string | null
}

/** list_payment_attempts — every charge against the team, across invoices. */
export interface PaymentAttempt {
	name: string
	status:
		| 'Initiated'
		| 'Authorised'
		| 'Captured'
		| 'Failed'
		| 'Refunded'
		| (string & {})
	amount: number
	currency: Currency
	gateway: string | null
	invoice: string | null
	failure_code: string | null
	/** The gateway's own wording — kept for quoting to support. */
	failure_reason: string | null
	/** The decline said to the cardholder. Null unless the attempt failed. */
	reason: string | null
	retry_number: number | null
	gateway_transaction_id: string | null
	/** When the payment actually happened — completed, else initiated, else the
	 *  row's own creation. Never render `creation`: for a backfilled attempt that
	 *  is the day it was imported. */
	at: string
	creation: string
}

/** A team-level metered service as the dashboard lists it. */
export interface ServiceRow {
	service_subject: string
	plan: string
	title: string | null
	resource_type: string | null
	cluster: string | null
	currency: string
	unit: string | null
	billing_type?: string | null
	settlement_mode: string
	reporting_mode?: string
	allowance: number
	period_usage: number
	locked_rate?: number
}

export interface MeteredServicePlan {
	name?: string
	resource_type: string | null
	rate: number
	allowance?: number
	unit?: string
}

export interface MeteredServices {
	currency: string
	services: ServiceRow[]
	available_plans: MeteredServicePlan[]
}

/** One line of "what you're paying for" — a server or a metered service. */
export type PayingForItem =
	| { kind: 'server'; id: string; cost: number | null; sub: SubscriptionRow }
	| { kind: 'service'; id: string; cost: number | null; service: ServiceRow }

/** The open free trial of a server's site, from `signups.trial.get_status`. */
export interface ServerTrial {
	state: 'Active' | 'Ended'
	/** An ended trial whose team has a payment method, so it can be kept. */
	can_keep?: boolean
	/** The team has a payment method, but the plan is above its spending limit. */
	held?: boolean
	ends_on: string
	days_left: number
	deletes_on: string | null
	/** The plan the site converts to, or null when Central has no creation record. */
	plan: TrialPlan | null
}

export interface TrialPlan {
	name: string
	title: string
	monthly_rate: number
	currency: Currency | null
}

/** A paid plan a trial site may move to when it converts. */
export interface TrialPlanChoice {
	name: string
	title: string
	/** For example "0.5 vCPU · 2 GB RAM · 40 GB SSD". */
	specs: string
	monthly_rate: number
	currency: Currency
}
