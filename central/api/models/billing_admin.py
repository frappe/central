from datetime import date, datetime
from typing import Any

from pydantic import ConfigDict, Field

from central.api.models.base import ResponseModel

# --- revenue ------------------------------------------------------------------


class RevenueSummary(ResponseModel):
	"""Billed, collected and outstanding across all teams, in INR."""

	total_billed: float
	total_collected: float
	outstanding: float
	invoice_count: int
	by_status: dict[str, int]
	currency: str


class RevenueMonth(ResponseModel):
	month: str
	label: str
	billed: float
	collected: float


class ClusterSpend(ResponseModel):
	cluster: str
	amount: float


class TeamSpend(ResponseModel):
	team: str
	amount: float


class GatewayPayments(ResponseModel):
	total: int
	captured: int
	success_rate: float


class PaymentAnalytics(ResponseModel):
	by_gateway: dict[str, GatewayPayments]
	failure_reasons: dict[str, int]


class AgingBucket(ResponseModel):
	count: int
	amount: float


class FreeTrialCosts(ResponseModel):
	total_subsidy: float
	by_cluster: dict[str, float]
	by_plan: dict[str, float]


class AdminInvoice(ResponseModel):
	"""An invoice of any team, with what is still owed on it."""

	name: str
	team: str
	status: str
	total: float
	amount_paid: float
	currency: str | None
	period_start: date | None
	period_end: date | None
	due_date: date | None
	outstanding: float


# --- catalog ------------------------------------------------------------------


class AdminCatalogPlan(ResponseModel):
	name: str
	title: str | None
	billing_cycle: str | None
	is_active: int
	inr_rate: float
	active_resources: int


class AdminCatalogCluster(ResponseModel):
	cluster: str
	resources: int
	teams: int


class AdminCatalog(ResponseModel):
	plans: list[AdminCatalogPlan]
	clusters: list[AdminCatalogCluster]


class ConfiguredPlanResponse(ResponseModel):
	plan: str


class PlanRateResponse(ResponseModel):
	plan: str
	currency: str
	cluster: str
	rate: float


class ClusterConsumption(ResponseModel):
	cluster: str
	resources: int
	monthly: float
	currency: str


class PlanConsumption(ResponseModel):
	plan: str
	resources: int
	monthly: float
	currency: str


class TrialConversion(ResponseModel):
	total_teams: int
	trial: int
	paid: int
	converted: int
	conversion_rate: float


class TrialInvoice(ResponseModel):
	name: str
	subtotal: float
	period_start: str
	period_end: str


class TrialTeam(ResponseModel):
	team: str
	on_trial: bool
	tier: str
	subsidy: float
	currency: str | None
	invoices: list[TrialInvoice]


class TrialDetail(ResponseModel):
	entry_tier: str | None
	still_on_trial: int
	converted: int
	trial_subsidy_inr: float
	converted_subsidy_inr: float
	total_subsidy_inr: float
	teams: list[TrialTeam]


class TrialCosts(ResponseModel):
	unconverted_subsidy: float
	converted_cost: float
	total: float


# --- teams --------------------------------------------------------------------


class TeamBillingSubscription(ResponseModel):
	name: str
	plan: str | None
	server_id: str | None
	account_standing: str | None
	cluster: str | None


class TeamBillingInvoice(ResponseModel):
	name: str
	status: str
	total: float
	amount_paid: float
	currency: str | None
	period_end: date | None


class TeamPaymentAttempt(ResponseModel):
	name: str
	status: str
	amount: float
	currency: str | None
	gateway: str | None
	failure_code: str | None
	resolved_by: str | None


class TeamBilling(ResponseModel):
	"""One team's billing picture, in the team's own currency."""

	team: str
	currency: str
	tier: str
	subscriptions: list[TeamBillingSubscription]
	invoices: list[TeamBillingInvoice]
	payment_attempts: list[TeamPaymentAttempt]
	credit_balance: float


class CreditAdjustmentResponse(ResponseModel):
	ledger_entry: str
	new_balance: float


class TeamStanding(ResponseModel):
	team: str
	standing: str


class Retention(ResponseModel):
	total_teams: int
	active: int
	at_risk: int
	churned: int
	retention_rate: float
	active_rate: float
	teams: list[TeamStanding]


class BillingMetrics(ResponseModel):
	team_count: int
	paying_on_time: int
	delinquent: int
	suspended: int
	payment_failures: int
	mrr: float
	active_subscriptions: int


class TeamRollup(ResponseModel):
	"""A row of the admin team table. `credit_balance` is in INR."""

	team: str
	standing: str
	mrr: float
	subscriptions: int
	resources: int
	tier: str
	open_invoices: int
	invoices: int
	credit_balance: float
	currency: str


class PaymentFailure(ResponseModel):
	name: str
	team: str
	invoice: str | None
	amount: float
	currency: str | None
	gateway: str | None
	failure_code: str | None
	failure_reason: str | None
	creation: datetime


class OwedInvoice(ResponseModel):
	name: str
	status: str
	total: float
	amount_paid: float
	due_date: date | None


class DelinquentTeam(ResponseModel):
	team: str
	standing: str
	outstanding: float
	invoices: list[OwedInvoice]


class SetupLockClearedResponse(ResponseModel):
	team: str
	cleared_at: datetime | None


class MandateAuthorisationRefund(ResponseModel):
	authorisation_refunded_at: datetime | None
	authorisation_refund_error: str | None


# --- gateways -----------------------------------------------------------------


class AdminGatewayCurrency(ResponseModel):
	name: str
	currency: str | None
	is_default: int


class AdminGateway(ResponseModel):
	"""A configured payment gateway, without its secrets."""

	name: str
	adapter_key: str | None
	is_enabled: int
	supports_mandates: int
	credentials_validated_at: datetime | None
	webhook_endpoint_id: str | None
	currencies: list[AdminGatewayCurrency]


class GatewayRoute(ResponseModel):
	"""Which gateway takes a currency. `gateway` is None when no enabled gateway is its default."""

	currency: str
	gateway: str | None
	adapter_key: str | None


class DefaultGatewayResponse(ResponseModel):
	gateway: str
	currency: str
	is_default: int


class WebhookReport(ResponseModel):
	missing: list[str]
	not_used: list[str]
	is_active: bool
	url_matches: bool
	expected_url: str


class WebhookRegistration(ResponseModel):
	registered: bool
	webhook_endpoint_id: str | None
	previous: str | None


# --- corrections --------------------------------------------------------------


class SettleMethod(ResponseModel):
	name: str
	label: str
	gateway: str | None
	is_chargeable: bool
	reason: str | None


class SettleOptions(ResponseModel):
	invoice: str
	currency: str
	due: float
	methods: list[SettleMethod]
	wallet_balance: float


class SettleInvoiceResponse(ResponseModel):
	"""A charge result (`charged`, `attempt`, ...) or a wallet settlement (`applied`)."""

	invoice: str | None = None
	charged: bool | None = None
	reason: str | None = None
	attempt: str | None = None
	status: str | None = None
	hold_until: str | None = None
	failure_code: str | None = None
	applied: float | None = None


class InvoiceStatusResponse(ResponseModel):
	invoice: str
	status: str


class InvoiceRefund(ResponseModel):
	name: str
	destination: str | None
	partial: int
	late_capture: int
	amount: float
	net_amount: float
	tax_amount: float
	promotional_amount: float
	status: str
	payment_attempt: str | None
	attempts: int
	gateway_refund_id: str | None
	credit_note_id: str | None
	payment_record_id: str | None
	advance_id: str | None
	promotional_record_id: str | None


class InvoiceRefunds(ResponseModel):
	invoice: str
	refunds: list[InvoiceRefund]


class RetriedRefunds(ResponseModel):
	invoice: str
	retried: int


class UsageCorrectionStatus(ResponseModel):
	correction: str
	status: str


# --- accounting ---------------------------------------------------------------


class AccountingCheck(ResponseModel):
	record: str
	doctype: str
	name: str | None
	state: str
	detail: str


class ManualSetupGap(ResponseModel):
	check: str
	detail: str


class AccountingPreview(ResponseModel):
	"""The accounting documents a push would post, keyed by doctype. Each is a raw ERPNext payload."""

	model_config = ConfigDict(serialize_by_alias=True, validate_by_alias=True)

	customer: dict[str, Any] | None = Field(None, alias="Customer")
	address: dict[str, Any] | None = Field(None, alias="Address")
	contact: dict[str, Any] | None = Field(None, alias="Contact")
	payment_entry: dict[str, Any] | None = Field(None, alias="Payment Entry")
	sales_invoice: dict[str, Any] | None = Field(None, alias="Sales Invoice")


class AccountingPush(ResponseModel):
	sent: list[str]
	failed: str | None
	error: str | None


class AccountingCustomerLink(ResponseModel):
	profile_id: str | None
	address_id: str | None
	contact_id: str | None


# --- services -----------------------------------------------------------------


class AdminServiceSubscription(ResponseModel):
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


class AdminServicePlan(ResponseModel):
	plan: str
	title: str | None
	category: str | None
	billing_type: str | None
	settlement_mode: str
	reporting_mode: str
	resource_type: str | None
	unit: str | None
	allowance: float
	rate: float | None
	priced_clusters: list[str]
	currency: str


class AdminTeamServices(ResponseModel):
	team: str
	currency: str
	services: list[AdminServiceSubscription]
	available_plans: list[AdminServicePlan]


class AdminServiceSubscriptionResponse(ResponseModel):
	subscription: str
	service_subject: str
	reused: bool
	upgraded: bool
	locked_rate: float | None
	currency: str | None


# --- rerating -----------------------------------------------------------------


class ReratedInvoice(ResponseModel):
	invoice: str
	team: str
	currency: str | None
	old_total: float
	new_total: float
	delta: float


class ReratingPreview(ResponseModel):
	resource_type: str
	period_start: str
	period_end: str
	invoices: list[ReratedInvoice]
	changed: int
	net_delta: float


# --- projection ---------------------------------------------------------------


class ProjectionEnd(ResponseModel):
	"""Where a team stands after the last projected month."""

	balance: float
	standing: str | None
	suspended_on: str | None
	tier_cap: float | None


class ProjectedScenario(ResponseModel):
	"""The scenario a projection ran under. Overrides and events are the scenario's own rows."""

	name: str | None
	scenario_name: str | None
	overrides: dict[str, Any]
	rate_overrides: list[dict[str, Any]]
	events: list[dict[str, Any]]
	outcome_mode: str | None
	months: int


class LibraryScenarioSummary(ResponseModel):
	key: str
	title: str
	question: str
	look_for: str


class LibraryScenario(LibraryScenarioSummary):
	months: int


class Projection(ResponseModel):
	"""A team projected over one period, or rolled over several (`months`, `ends`, `events`).

	The nested invoice, calendar, outcome, behaviour and month parts are the projection engine's plain data."""

	team: str
	as_of: str
	currency: str | None
	injected_events: list[dict[str, Any]]
	refused: list[dict[str, Any]]
	period_start: str | None = None
	period_end: str | None = None
	invoice: dict[str, Any] | None = None
	calendar: dict[str, Any] | None = None
	outcome: dict[str, Any] | None = None
	in_flight: list[dict[str, Any]] | None = None
	behaviour: dict[str, Any] | None = None
	months: list[dict[str, Any]] | None = None
	ends: ProjectionEnd | None = None
	events: list[dict[str, Any]] | None = None
	repricing: dict[str, Any] | None = None
	scenario: ProjectedScenario | None = None
	library: LibraryScenarioSummary | None = None


class ScenarioComparison(ResponseModel):
	overrides: dict[str, Any]
	rate_overrides: list[dict[str, Any]]
	events: list[dict[str, Any]]
	live: Projection
	altered: Projection
	changed: bool
	repricing: dict[str, Any] | None = None
	explanation: str | None = None


class ProjectionDifference(ResponseModel):
	"""One value that moved, at its path in the projection. The values are as the projection holds them."""

	path: str
	before: Any
	after: Any


class ScenarioDrift(ResponseModel):
	scenario: str
	projected_at: str | None
	changed: bool
	differences: list[ProjectionDifference]
	worst: ProjectionDifference | None
	reads_absent_from_the_cassette: int


class CohortBatch(ResponseModel):
	batch: str
	teams: int
	months: int


class CohortStratum(ResponseModel):
	currency: str | None
	trust_tier_level: str | None
	population: int
	sampled: int
	weight: float


class CohortSample(ResponseModel):
	batch: str
	sample_size: int
	population: int
	strata: list[CohortStratum]


class CohortSize(ResponseModel):
	teams: int
	months: int
	estimated_seconds: float
	budget_seconds: int
	within_budget: bool
	synchronous: bool


class BlastSummary(ResponseModel):
	"""How many teams a change reaches. Money is extrapolated only when the batch was sampled."""

	teams: int
	revenue_delta: dict[str, float]
	newly_short: int
	newly_suspending: int
	suspension_moved_earlier: int
	suspension_moved_later: int
	provisional_metrics: bool
	sampled: bool
	sample_size: int | None = None
	population: int | None = None
	revenue_delta_extrapolated: dict[str, float] | None = None
	note: str | None = None


class BatchComparison(ResponseModel):
	live_batch: str
	altered_batch: str
	scenario: str | None
	summary: BlastSummary
	headline: str
	newly_suspending: list[str]
	newly_short: list[str]
	suspension_moved_earlier: list[str]


# --- plan configurator --------------------------------------------------------


class RungCountResponse(ResponseModel):
	count: int


class RungRate(ResponseModel):
	currency: str
	rate: float


class PreviewRung(ResponseModel):
	plan_name: str | None
	label: str | None
	vcpu: float | None
	memory_gb: float | None
	disk_gb: float | None
	transfer_gb: float | None
	multiplier: float | None
	rates: list[RungRate]


class ConfiguratorPreview(ResponseModel):
	rungs: list[PreviewRung]
	currencies: list[str]


class GenerationQueued(ResponseModel):
	enqueued: bool
	cluster: str | None


class ComponentRowsSeeded(ResponseModel):
	added: int
	rows: int


class AppliedComponentRate(ResponseModel):
	resource_type: str
	currency: str


class ComponentCardApplied(ResponseModel):
	"""`incomplete` maps each currency to the resource types it still has no rate for."""

	applied: list[AppliedComponentRate]
	cluster: str | None
	incomplete: dict[str, list[str]]


class PresetPricingWarning(ResponseModel):
	plan: str
	currency: str
	cluster: str
	flat_rate: float
	component_sum: float
	kind: str


class PricingWarnings(ResponseModel):
	warnings: list[PresetPricingWarning]
