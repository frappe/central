from datetime import date, datetime

from central.api.models.base import ResponseModel
from central.api.models.servers import CatalogPlan, PlanCapacity, PlanProfile, RateCardEntry

# --- payment methods ------------------------------------------------------------


class PaymentGatewayOption(ResponseModel):
	name: str
	adapter_key: str
	label: str
	subtitle: str


class CheckoutPrefill(ResponseModel):
	"""The contact details Razorpay Checkout shows filled in. Only the known ones are sent."""

	name: str | None = None
	email: str | None = None
	contact: str | None = None


class PaymentMethodSetup(ResponseModel):
	"""The handles the gateway SDK needs to save a method. Each gateway sends its own handles."""

	payment_method: str
	order_id: str | None = None
	customer_id: str | None = None
	key_id: str | None = None
	recurring: int | None = None
	client_secret: str | None = None
	setup_intent_id: str | None = None
	approve_url: str | None = None
	prefill: CheckoutPrefill | None = None
	gateway: str | None = None
	adapter_key: str | None = None
	method_type: str | None = None


class PaymentMethodConfirmation(ResponseModel):
	payment_method: str
	status: str
	message: str | None = None


class HostedSetupStatus(ResponseModel):
	"""A hosted card setup: `pending` until the gateway has saved the card."""

	status: str
	active: bool
	payment_method: str | None = None
	label: str | None = None
	message: str | None = None


class RemovePaymentMethodResponse(ResponseModel):
	deleted: str
	new_default: str | None
	mandate_revoked: bool


class ReconcilePaymentSetupResponse(ResponseModel):
	activated: int


class SavedPaymentMethod(ResponseModel):
	name: str
	label: str
	method_type: str | None
	is_default: bool
	status: str


class PaymentMethodRow(ResponseModel):
	name: str
	method_type: str | None
	status: str
	display_label: str | None
	is_default: int
	priority: int
	reauth_required: int
	expiry_month: int | None
	expiry_year: int | None
	mandate_max_amount: float | None
	mandate_currency: str | None
	needs_replacing: bool


class PaymentInstrument(ResponseModel):
	"""One tile on a payment surface. The instrument picks the gateway."""

	instrument: str
	label: str
	description: str
	networks: list[str]
	gateway: str
	adapter_key: str
	surface: str


class PaymentMethodOptions(ResponseModel):
	gateway: str | None
	adapter_key: str | None
	currency: str
	instruments: list[PaymentInstrument]
	note: str | None
	methods: list[str]
	publishable_key: str | None
	allow_upi: bool
	upi_block_reason: str | None
	upi_limit: float | None


class SetupWait(ResponseModel):
	message: str | None
	seconds: int | None


class DefaultPaymentMethod(ResponseModel):
	payment_method: str
	is_default: int
	priority: int


class PaymentMethodOrder(ResponseModel):
	team: str
	ordered: list[str]


# --- checkout and top-ups -------------------------------------------------------


class HostedCheckout(ResponseModel):
	"""A hosted checkout to send the payer to. A payment checkout also names its amount."""

	checkout_url: str
	reference: str
	gateway: str
	adapter_key: str | None
	amount: float | None = None
	currency: str | None = None


class CheckoutStatus(ResponseModel):
	status: str
	success: bool
	message: str
	balance: float | None = None
	invoice: str | None = None
	invoice_status: str | None = None


class GatewayOrder(ResponseModel):
	"""The handles of a gateway order. Each gateway sends its own handles."""

	order_id: str | None = None
	key_id: str | None = None
	amount_in_subunits: int | None = None
	customer_id: str | None = None
	client_secret: str | None = None
	payment_intent_id: str | None = None
	publishable_key: str | None = None
	approve_url: str | None = None
	client_id: str | None = None


class TopUpOrderResponse(GatewayOrder):
	gateway: str
	adapter_key: str
	display_paypal: bool
	amount: float
	gst: float
	total: float
	currency: str
	receipt: str


class InvoiceCheckoutOrder(GatewayOrder):
	"""An on-session invoice order. `created` is false, with a `reason`, when nothing was opened."""

	created: bool
	reason: str | None = None
	attempt: str | None = None
	gateway: str | None = None
	adapter_key: str | None = None
	amount: float | None = None
	currency: str | None = None
	receipt: str | None = None


class InvoiceCheckoutConfirmation(ResponseModel):
	confirmed: bool
	attempt: str
	status: str
	settled: bool | None = None


class InvoiceCharge(ResponseModel):
	"""The result of charging an invoice. `reason` says why nothing was charged."""

	charged: bool
	reason: str | None = None
	attempt: str | None = None
	invoice: str | None = None
	status: str | None = None
	hold_until: str | None = None
	failure_code: str | None = None


class FallbackOffer(ResponseModel):
	offer: PaymentInstrument | None
	amount: float | None = None
	currency: str | None = None


class TopUpOptions(ResponseModel):
	currency: str
	instruments: list[PaymentInstrument]
	gst_rate: float
	tax_label: str | None


class TopUpCredit(ResponseModel):
	ledger_entry: str
	new_balance: float


# --- plans and services ---------------------------------------------------------


class ServerPlanCatalog(ResponseModel):
	"""The plans a server can take, grouped by sub-category, with the team's spend headroom."""

	team: str
	cluster: str | None
	currency: str
	tier: str | None
	max_spend: float
	current_spend: float
	available: float
	spend_limit_enforced: bool
	included_transfer_gb: int
	capacity: PlanCapacity
	plans: dict[str, list[CatalogPlan]]
	rate_card: dict[str, RateCardEntry]
	profiles: list[PlanProfile]


class EmptyPlanCatalog(ResponseModel):
	"""No plans, for a server with no region yet."""

	plans: dict[str, list[CatalogPlan]]


class ChangePlanResponse(ResponseModel):
	"""A plan change. A queued resize also carries the status of its action."""

	queued: bool
	resized: bool
	progress_url: str | None
	subscription: str | None = None
	action: str | None = None
	status: str | None = None
	resource_id: str | None = None
	title: str | None = None
	error: dict | None = None


class PlanOption(ResponseModel):
	name: str
	title: str
	subtitle: str
	price: str
	is_current: bool
	note: str | None


class PlanOptions(ResponseModel):
	"""The plans of the Change-plan list. `selected` is set on an open trial only."""

	currency: str
	provider: str | None
	region: str | None
	current: str | None
	plans: list[PlanOption]
	sufficient: bool
	selected: str | None = None


class ServicePlan(ResponseModel):
	plan: str
	title: str | None
	category: str
	billing_type: str | None
	settlement_mode: str
	reporting_mode: str
	resource_type: str | None
	unit: str | None
	allowance: float
	rate: float | None
	priced_clusters: list[str]
	currency: str


class ServicePlanList(ResponseModel):
	plans: list[ServicePlan]
	currency: str


class TeamService(ResponseModel):
	subscription: str
	service_subject: str
	plan: str | None
	title: str | None
	cluster: str | None
	currency: str | None
	locked_rate: float | None
	billing_type: str | None
	settlement_mode: str
	reporting_mode: str
	resource_type: str | None
	unit: str | None
	allowance: float
	period_usage: float


class TeamServiceList(ResponseModel):
	services: list[TeamService]


class MeteredServices(ResponseModel):
	currency: str
	services: list[TeamService]
	available_plans: list[ServicePlan]


class ServiceSubscriptionResponse(ResponseModel):
	subscription: str
	service_subject: str
	reused: bool
	upgraded: bool
	locked_rate: float | None
	currency: str | None


class ServiceAllowance(ResponseModel):
	"""The allowance of a subscribed service. Only `exists` is sent when the team has none."""

	exists: bool
	service_subject: str | None = None
	plan: str | None = None
	settlement_mode: str | None = None
	unit: str | None = None
	allowance: float | None = None
	used: float | None = None
	remaining: float | None = None
	blocked: bool | None = None


class RecordedUsage(ResponseModel):
	recorded: bool
	service_subject: str


class ComposedSubscription(ResponseModel):
	subscription: str
	resource_id: str
	locked_rate: float | None
	currency: str | None


class LockDisclosure(ResponseModel):
	locked_rate: float
	list_rate: float
	currency: str
	gives_up: float


# --- trials ---------------------------------------------------------------------


class TrialPlan(ResponseModel):
	name: str
	title: str
	monthly_rate: float | None
	currency: str | None


class TrialPlanChoice(ResponseModel):
	name: str
	title: str
	specs: str
	monthly_rate: float
	currency: str


class ServerTrial(ResponseModel):
	state: str
	can_keep: bool
	held: bool
	ends_on: date
	days_left: int
	deletes_on: date | None
	plan: TrialPlan | None
	app: str | None


class TeamOpenTrial(ResponseModel):
	"""The team's open trial. The server and site are None for a caller who cannot view them."""

	state: str
	server: str | None
	site: str | None
	deletes_on: date | None
	product: str | None
	product_title: str
	plan: TrialPlan | None


class ComposedConfig(ResponseModel):
	"""The running config of a server with a live subscription, for the resize slider."""

	resizable: bool
	composed: bool
	subscription: str
	sub_category: str | None
	plan: str | None
	vcpus: float
	memory_gb: float
	disk_gb: int
	available: float
	lock: LockDisclosure | None


class UnresizableConfig(ResponseModel):
	"""A server with no live subscription, with the open trial that explains why."""

	resizable: bool
	composed: bool
	trial: ServerTrial | None
	trial_plans: list[TrialPlanChoice]
	starting: bool


# --- account --------------------------------------------------------------------


class Whoami(ResponseModel):
	user: str
	team: str | None
	is_operator: bool


class WelcomeCredit(ResponseModel):
	amount: float
	currency: str
	validity_days: int


class BillingProfile(ResponseModel):
	"""The stored profile fields, None before a profile exists, and the setup state the console gates on."""

	team: str
	complete: bool
	missing: list[str]
	missing_labels: list[str]
	currency_locked: bool
	supported_currencies: list[str]
	gst_lapsed: bool
	gst_state_missing: bool
	igst_rate: float | None
	payment_method_required: bool
	welcome_credit: WelcomeCredit | None
	open_trial: TeamOpenTrial | None
	currency: str | None = None
	legal_name: str | None = None
	email: str | None = None
	phone: str | None = None
	gstin: str | None = None
	gst_status: str | None = None
	gst_category: str | None = None
	gst_status_checked_at: datetime | None = None
	address_line1: str | None = None
	address_line2: str | None = None
	city: str | None = None
	state: str | None = None
	country: str | None = None
	pincode: str | None = None


class InAppBillingProfile(BillingProfile):
	countries: list[str]
	india_states: list[str]


class BillingGeo(ResponseModel):
	countries: list[str]
	india_states: list[str]


class SaveBillingProfileResponse(ResponseModel):
	saved: bool
	team: str
	gstin: str | None
	currency: str | None
	setup_complete: bool
	missing: list[str]
	missing_labels: list[str]


class InAppSaveBillingProfileResponse(ResponseModel):
	saved: bool
	team: str
	currency: str | None
	gstin: str | None


class GstRecheck(ResponseModel):
	team: str
	queued: bool
	gst_status: str | None
	gst_lapsed: bool


class BillingSettings(ResponseModel):
	team: str
	min_balance: float
	spend_alert_threshold: float
	payment_day: int
	payment_day_changes_left: int
	last_payment_day: int
	payment_day_changes_per_cycle: int
	suspension_day: int
	last_payment_day_with_retries: int


class SaveBillingSettingsResponse(ResponseModel):
	saved: bool


class CollectionModeState(ResponseModel):
	collection_mode: str
	action_required: bool
	reason: str | None
	threshold: float | None
	choices: list[str]
	can_return_to_auto: bool
	choice: str | None
	manual_offered: bool
	charged_method: str | None


class TopUpDueLabels(ResponseModel):
	"""The top-up amounts as the reminder email shows them."""

	amount: str
	amount_with_gst: str | None
	tax_label: str | None
	payment_date: str
	limit: str | None
	limit_tax_note: str | None


class TopUpDue(ResponseModel):
	amount: float
	amount_with_gst: float
	tax_label: str | None
	date: str
	limit: float
	has_method: bool
	includes_earlier_gst: bool
	labels: TopUpDueLabels


class CollectionStatus(CollectionModeState):
	top_up_due: TopUpDue | None
	projected_total: float
	tax_note: str | None
	limit_tax_note: str | None
	wallet_balance: float
	shortfall: float
	currency: str
	mandate_gap_note: str | None


class TeamOverview(ResponseModel):
	team: str
	tier: str | None
	max_spend: float
	standing: str
	resources: int
	clusters: int
	currency: str


class TierLevel(ResponseModel):
	tier: str
	sequence: int
	max_spend: float | None
	max_resource_count: int | None
	min_paid_invoices: int | None
	min_cumulative_paid: float | None


class TrustProgress(ResponseModel):
	resources_used: int
	paid_invoices: int
	cumulative_paid: float
	first_paid_at: datetime | None
	last_paid_invoice_amount: float


class TrustTier(ResponseModel):
	team: str
	currency: str
	current: TierLevel | None
	next: TierLevel | None
	is_top_tier: bool
	spending_limit: float
	running_monthly: float
	progress: TrustProgress
	all_levels: list[TierLevel | None]


class InvoiceGroup(ResponseModel):
	"""Invoices in one state. Amount and currency are None without `billing:view`."""

	count: int
	amount: float | None
	currency: str | None
	suspends_on: date | None


class BillingStanding(ResponseModel):
	overdue: InvoiceGroup | None
	held: InvoiceGroup | None


# --- invoices, credits and forecast ---------------------------------------------


class BillingLine(ResponseModel):
	"""One charge row. `server` and `server_id` are sent on plan lines only."""

	item: str
	kind: str
	detail: str | None
	resource_type: str | None
	plan: str | None
	subscription_resource: str | None
	days: float | None
	hours: float | None
	quantity: float | None
	rate: float | None
	amount: float
	unit: str | None
	charge_date: date | None
	basis: str
	project: str | None
	project_title: str | None
	server: str | None = None
	server_id: str | None = None


class Forecast(ResponseModel):
	period_start: str
	period_end: str
	projected_total: float
	subtotal: float
	previous_total: float | None
	previous_label: str | None
	measured: float
	estimated: float
	has_estimates: bool
	tax_amount: float
	tax_type: str | None
	tax_label: str | None
	tax_note: str | None
	limit_tax_note: str | None
	credit_balance: float
	expected_collection: float
	shortfall: float
	days_remaining: int
	currency: str
	credit_alert: bool
	line_items: list[BillingLine]


class TeamSubscription(ResponseModel):
	name: str
	resource_id: str | None
	server: str | None
	has_server: bool
	gateway_url: str | None
	status: str | None
	plan: str | None
	plan_title: str | None
	cluster: str | None
	region: str | None
	billing_cycle: str | None
	account_standing: str | None
	enabled: int
	monthly_rate: float | None
	currency: str
	project: str | None
	project_title: str | None


class SubscriptionBillingState(ResponseModel):
	name: str
	enabled: int


class SubscriptionProject(ResponseModel):
	name: str
	project: str | None


class InvoiceSummary(ResponseModel):
	name: str
	period_start: date
	period_end: date
	status: str
	invoice_type: str
	total: float
	amount_paid: float
	currency: str
	due_date: date | None
	output_tax_type: str | None
	output_tax_rate: float
	output_tax_amount: float
	zero_rating_reason: str | None
	gst_state: str | None
	gst_state_recorded: int
	has_pdf: bool
	tax_note: str | None


class InvoiceActivity(ResponseModel):
	at: str | None
	kind: str
	title: str
	detail: str | None
	amount: float
	currency: str
	theme: str


class PaidWith(ResponseModel):
	label: str | None
	method_type: str | None


class InvoiceDetail(ResponseModel):
	name: str
	team: str
	status: str
	invoice_type: str
	period_start: str
	period_end: str
	currency: str
	subtotal: float
	output_tax_type: str | None
	output_tax_rate: float
	output_tax_amount: float
	zero_rating_reason: str | None
	tax_label: str | None
	tax_reason: str | None
	total: float
	credit_applied: float
	advance_tax_applied: float
	expected_collection: float
	amount_paid: float
	due_date: str | None
	hold_reason: str | None
	is_issued: bool
	has_pdf: bool
	payment_in_progress: bool
	paid_with: PaidWith | None
	items: list[BillingLine]
	activity: list[InvoiceActivity]


class PaymentAttemptRow(ResponseModel):
	name: str
	status: str
	amount: float
	currency: str | None
	gateway: str | None
	invoice: str | None
	failure_code: str | None
	failure_reason: str | None
	retry_number: int
	gateway_transaction_id: str | None
	initiated_at: datetime | None
	completed_at: datetime | None
	creation: datetime
	at: str
	reason: str | None


class WalletBalance(ResponseModel):
	balance: float
	currency: str | None


class ExpiringCredit(ResponseModel):
	amount: float
	expires_on: date
	ledger_entry: str


class TeamCreditBalance(ResponseModel):
	balance: float
	currency: str
	expiring: list[ExpiringCredit]


class CreditLedgerEntry(ResponseModel):
	name: str
	entry_type: str
	amount: float
	tax_amount: float
	running_balance: float
	currency: str | None
	note: str | None
	created_at: datetime | None
	reference_type: str | None
	reference_name: str | None
	has_receipt: bool
	tax_label: str | None


# --- the next payment -----------------------------------------------------------


class PaymentBlocker(ResponseModel):
	code: str
	title: str
	fix: str | None


class ChargingMethod(ResponseModel):
	label: str | None
	method_type: str | None
	card_network: str | None
	ceiling: float | None


class NextPayment(ResponseModel):
	currency: str
	amount: float
	tax_note: str | None
	charge_on: str | None
	invoice: str | None
	period_end: str | None
	collection_mode: str | None
	debit_held: bool
	method: ChargingMethod | None
	will_auto_charge: bool
	blockers: list[PaymentBlocker]
	payment_in_progress_since: str | None
	next_retry_on: str | None
	suspends_on: str | None
	suspended_since: str | None


class PredebitNotice(ResponseModel):
	queued_at: str
	invoice: str | None
	subject: str | None
	status: str | None


class DunningStage(ResponseModel):
	date: str
	stage: str
	day: int


class PaymentSchedule(NextPayment):
	notices: list[PredebitNotice]
	if_unpaid: list[DunningStage]


class CycleUsage(ResponseModel):
	used: float
	allowance: float
	unit: str | None
	over: bool


class CycleCostItem(ResponseModel):
	resource_id: str
	title: str
	plan: str | None
	cluster: str | None
	is_service: bool
	amount: float
	currency: str
	usage: CycleUsage | None


class CycleCosts(ResponseModel):
	currency: str
	items: list[CycleCostItem]
	total: float


# --- in-app billing tab ---------------------------------------------------------


class ServerSpecs(ResponseModel):
	cpu: str | None
	memory: str | None
	storage: str | None


class SummaryPlan(ResponseModel):
	name: str | None
	subtitle: str
	specs: ServerSpecs


class SummaryEstimate(ResponseModel):
	amount: str
	note: str | None


class SummaryCredit(ResponseModel):
	amount: str
	note: str
	warning: bool
	available: bool


class NextBillLine(ResponseModel):
	item: str
	detail: str | None
	amount: str


class NextBill(ResponseModel):
	"""One server's share of the team's next bill, as formatted money."""

	amount: str
	subtotal: str
	tax: str | None
	tax_type: str | None
	charge_on: str | None
	days_left: int
	lines: list[NextBillLine]
	blockers: list[PaymentBlocker]


class SummaryPaymentMethod(ResponseModel):
	label: str
	name: str


class AiCredits(ResponseModel):
	state: str
	window: str
	cap: float
	spent: float | None
	note: str | None


class PendingPlanChange(ResponseModel):
	plan: str | None
	progress_url: str | None


class BillingSummary(ResponseModel):
	currency: str
	plan: SummaryPlan
	estimate: SummaryEstimate
	credit: SummaryCredit
	next_bill: NextBill
	payment_method: SummaryPaymentMethod | None
	profile_complete: bool
	trial: ServerTrial | None
	ai_credits: AiCredits | None
	plan_change: PendingPlanChange | None


class ManagedBilling(ResponseModel):
	"""Billing of a server that someone else, such as a partner, pays for."""

	managed_by: str | None


class ServerInvoice(ResponseModel):
	name: str
	period_start: str
	period_end: str
	status: str
	amount: str
	has_pdf: bool
	can_pay: bool


class InvoicePdf(ResponseModel):
	filename: str
	content: str


# --- projects -------------------------------------------------------------------


class ProjectRow(ResponseModel):
	name: str
	title: str
	enabled: int
	spending_limit: float
	resource_count: int
	standing: str | None
	committed_run_rate: float


class ProjectCreated(ResponseModel):
	name: str
	title: str
	enabled: int
	spending_limit: float


class ProjectTitle(ResponseModel):
	name: str
	title: str


class ProjectEnabled(ResponseModel):
	name: str
	enabled: int


class ProjectSpendingLimit(ResponseModel):
	name: str
	spending_limit: float


# --- reports --------------------------------------------------------------------


class SpendMonth(ResponseModel):
	month: str
	label: str
	subtotal: float
	total: float
	paid: float
	currency: str


class SpendSlice(ResponseModel):
	label: str
	amount: float


class SpendHistory(ResponseModel):
	currency: str
	from_date: str
	months: list[SpendMonth]
	by_product: list[SpendSlice]
	by_region: list[SpendSlice]
	total: float
	invoice_count: int


class StatementRow(ResponseModel):
	invoice: str
	period_start: str
	period_end: str
	status: str
	due_date: date | None
	is_issued: bool
	total: float
	tax: float
	credit_applied: float
	amount_paid: float


class Statement(ResponseModel):
	currency: str
	from_date: str
	to_date: str
	opening_outstanding: float
	charged: float
	settled_by_credits: float
	settled_by_payment: float
	closing_outstanding: float
	rows: list[StatementRow]


class TaxBucket(ResponseModel):
	tax_type: str
	taxable: float
	tax: float
	invoices: int


class TaxSummary(ResponseModel):
	"""What Central rated, a working paper and not the statutory filing."""

	currency: str
	from_date: str
	to_date: str
	by_type: list[TaxBucket]
	total_tax: float
	total_withheld: float
	is_working_paper: bool


class RefundRow(ResponseModel):
	name: str
	invoice: str | None
	amount: float
	currency: str | None
	destination: str | None
	status: str
	reason: str | None
	gateway_reference: str | None
	created_at: str
	completed_at: str | None


# --- service usage reports and webhooks -----------------------------------------


class RefusedUsageLine(ResponseModel):
	"""A report line that was not stored. `retry` says whether the service sends it again."""

	subject: str | None
	meter: str | None
	day: str | None
	dimension: str
	reason: str
	retry: bool


class ServiceReportAnswer(ResponseModel):
	accepted: int
	rejected: list[RefusedUsageLine]
	underived: int


class WebhookAnswer(ResponseModel):
	ok: bool
	stored: bool | None = None
	event: str | None = None
