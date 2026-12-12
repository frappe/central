# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import datetime

import frappe
from frappe.query_builder.functions import Count

from central.billing import settings
from central.billing.catalog.entitlements import cap_for, get_ladder
from central.billing.catalog.subscriptions import active_segments, plans_outside_spending_limit
from central.billing.doctype.invoice.invoice import unissued_filters
from central.billing.india_gst import INDIA
from central.billing.platform.invariants import Violation
from central.billing.revenue import credits, usage_correction_checks, usage_evidence, usage_retention
from central.billing.revenue.exchange_rates import month_rate

STALLED_HOURS = 3

# The accounting fields every issued invoice needs. A blank one holds every invoice.
ACCOUNTING_FIELDS = (
	"company",
	"company_address",
	"cost_center",
	"service_item",
	"in_state_template",
	"out_state_template",
)


def _internal_teams() -> set[str]:
	return set(frappe.get_all("Billing Profile", filters={"is_internal": 1}, pluck="team"))


def _profiles() -> dict:
	return {
		p.team: p
		for p in frappe.get_all(
			"Billing Profile",
			fields=[
				"team",
				"currency",
				"country",
				"legal_name",
				"address_line1",
				"city",
				"profile_id",
				"address_id",
				"contact_id",
				"collection_mode",
				"trust_tier_level",
				"trust_tier",
				"manual_override",
				"override_max_spend",
				"promotion_basis",
			],
		)
	}


def _billed_run_rates() -> dict[str, float]:
	"""Monthly run rate of every team the next run bills, internal teams left out."""
	internal = _internal_teams()
	rates: dict[str, float] = {}
	for segment in active_segments({"enabled": 1}):
		if segment.team not in internal:
			rates[segment.team] = rates.get(segment.team, 0.0) + frappe.utils.flt(segment.locked_rate)
	return rates


# --- billing profile ----------------------------------------------------------


def _teams_billed_this_month() -> set[str]:
	"""Every external team the next run bills: one with a segment open at some moment of this month."""
	now = frappe.utils.now_datetime()
	month = (frappe.utils.get_datetime(frappe.utils.get_first_day(now)), now)
	internal = _internal_teams()
	# A segment that closed this month still bills, so open segments alone miss its team.
	return {segment.team for segment in active_segments(during=month) if segment.team not in internal}


def check_currency_matches_country() -> list[Violation]:
	"""India is billed only in INR, and only India in INR."""
	return [
		Violation(
			check="B1",
			team=p.team,
			currency=p.currency,
			subject_doctype="Billing Profile",
			subject=p.team,
			detail=f"Billed in {p.currency} with a billing address in {p.country}.",
		)
		for p in _profiles().values()
		if p.country and p.currency and (p.country == INDIA) != (p.currency == "INR")
	]


def check_mandates_in_billing_currency() -> list[Violation]:
	"""A live payment method is set up in the team's billing currency."""
	profiles = _profiles()
	return [
		Violation(
			check="B2",
			team=m.team,
			currency=m.mandate_currency,
			subject_doctype="Payment Method",
			subject=m.name,
			detail=f"Set up in {m.mandate_currency}, but the team is billed in {profiles[m.team].currency}.",
		)
		for m in frappe.get_all(
			"Payment Method",
			filters={"status": ["!=", "Cancelled"], "mandate_currency": ["is", "set"]},
			fields=["name", "team", "mandate_currency"],
		)
		if m.team in profiles and m.mandate_currency != profiles[m.team].currency
	]


def check_billed_teams_are_invoiceable() -> list[Violation]:
	"""A team the next run bills has full billing details and, in Automatic mode, its accounting records."""
	from central.billing.ingester.connection import is_automatic

	profiles = _profiles()
	syncs = is_automatic()  # only then does a missing record hold the invoice
	found = []
	for team in sorted(_teams_billed_this_month()):
		profile = profiles.get(team)
		missing = [
			f
			for f in ("currency", "legal_name", "address_line1", "city", "country")
			if not (profile or {}).get(f)
		]
		unsynced = (
			syncs and profile and not (profile.profile_id and profile.address_id and profile.contact_id)
		)
		if missing or unsynced:
			found.append(
				Violation(
					check="B3",
					team=team,
					subject_doctype="Billing Profile",
					subject=team,
					detail=f"Its invoice will be held: missing {', '.join(missing)}."
					if missing
					else "Its invoice will be held: the team is not yet in the accounting system.",
				)
			)
	return found


def check_accounting_setup() -> list[Violation]:
	"""Billing Settings names every accounting record an issued invoice needs."""
	from central.billing.ingester.connection import enabled

	if not _billed_run_rates():
		return []
	if not enabled():
		return [
			Violation(
				check="B4",
				subject_doctype="Billing Settings",
				subject="Billing Settings",
				detail="Accounting sync is Off, so no invoice reaches the accounting system as a tax invoice.",
			)
		]
	values = frappe.get_cached_doc("Billing Settings")
	missing = [field for field in ACCOUNTING_FIELDS if not values.get(field)]
	if not values.receivable_accounts:
		missing.append("receivable_accounts")
	if not missing:
		return []
	return [
		Violation(
			check="B4",
			subject_doctype="Billing Settings",
			subject="Billing Settings",
			detail=f"Invoices cannot reach the accounting system until these are set: {', '.join(missing)}.",
		)
	]


# --- trust tier ---------------------------------------------------------------


def _spending_limit_run_rates() -> dict[str, float]:
	"""The part of each billed team's monthly run rate that uses its spending limit. A plan
	whose category is outside the spending limit is left out (ADR 0031)."""
	internal = _internal_teams()
	segments = [s for s in active_segments({"enabled": 1}) if s.team not in internal]
	outside = plans_outside_spending_limit({s.plan for s in segments})
	rates: dict[str, float] = {}
	for segment in segments:
		if segment.plan not in outside:
			rates[segment.team] = rates.get(segment.team, 0.0) + frappe.utils.flt(segment.locked_rate)
	return rates


def check_spend_within_tier() -> list[Violation]:
	"""The part of a team's monthly run rate that uses its spending limit fits its trust-tier cap."""
	profiles = _profiles()
	ladder = {level.name: level for level in get_ladder()}
	found = []
	for team, rate in _spending_limit_run_rates().items():
		profile = profiles.get(team)
		if not profile:
			continue
		cap = (profile.manual_override and profile.override_max_spend) or cap_for(
			ladder.get(profile.trust_tier_level) or {}, profile.currency
		)
		if rate > frappe.utils.flt(cap) + 0.01:
			found.append(
				Violation(
					check="T1",
					team=team,
					currency=profile.currency,
					subject_doctype="Billing Profile",
					subject=team,
					expected=frappe.utils.flt(cap),
					actual=rate,
					detail=f"Runs {rate} a month on a {profile.trust_tier_level or 'missing'} tier capped at {cap}.",
				)
			)
	return found


def check_servers_within_tier() -> list[Violation]:
	"""A team runs no more servers than its trust tier allows."""
	machine = frappe.qb.DocType("Virtual Machine")
	counts = dict(
		frappe.qb.from_(machine)
		.select(machine.team, Count("*"))
		.where(machine.status != "Terminated")
		.groupby(machine.team)
		.run()
	)
	profiles = _profiles()
	internal = _internal_teams()
	limits = {level.name: level.max_resource_count for level in get_ladder()}
	return [
		Violation(
			check="T2",
			team=team,
			subject_doctype="Billing Profile",
			subject=team,
			expected=limits.get(profiles[team].trust_tier_level, 0),
			actual=count,
			detail=f"Runs {count} servers on a tier that allows {limits.get(profiles[team].trust_tier_level, 0)}.",
		)
		for team, count in counts.items()
		if team in profiles
		and team not in internal
		and count > limits.get(profiles[team].trust_tier_level, 0)
	]


def check_tiers_list_an_ai_plan() -> list[Violation]:
	"""A trust tier that lists plans lists an AI plan too. A tier with no list allows every plan."""
	from central.billing.catalog.server_plans import _allowlist
	from central.services.ai_plan import get_plan_names

	ai_plans = get_plan_names()
	return [
		Violation(
			check="T4",
			subject_doctype="Trust Tier Level",
			subject=level.name,
			detail="Its Allowed Plans name no AI plan, so a team on it cannot pick one, and cannot create its first server.",
		)
		for level in get_ladder()
		if ai_plans and (listed := _allowlist(level.allowed_plans)) and not listed & ai_plans
	]


def check_tier_changes_are_recorded() -> list[Violation]:
	"""A tier above the entry rung was reached by the tier review or pinned with a reason."""
	entry = next((level.name for level in get_ladder() if level.is_default), None)
	found = []
	for p in _profiles().values():
		if not p.trust_tier_level or p.trust_tier_level == entry or p.promotion_basis:
			continue
		found.append(
			Violation(
				check="T3",
				team=p.team,
				subject_doctype="Billing Profile",
				subject=p.team,
				detail=f"On {p.trust_tier_level} with no recorded reason. Pin the tier and write why.",
			)
		)
	return found


# --- subscriptions and servers --------------------------------------------------


def _plans_billed_at_source_cost() -> set[str]:
	"""Plans whose usage bills at the service's own cost, converted at the month's rate, such as AI.

	Their catalog rate is 0 by design, so a missing rate is no fault."""
	meter = frappe.qb.DocType("Service Meter")
	includes = frappe.qb.DocType("Plan Includes")
	return set(
		frappe.qb.from_(includes)
		.join(meter)
		.on(meter.resource_type == includes.resource_type)
		.select(includes.parent)
		.distinct()
		.where(
			(includes.parenttype == "Plan") & meter.cost_currency.isnotnull() & (meter.cost_currency != "")
		)
		.run(pluck=True)
	)


def check_subscriptions_are_priced() -> list[Violation]:
	"""Every running subscription has a price: a locked rate, or a metered plan with a rate."""
	from central.billing.catalog.pricing import get_catalog_rates, resolve_rate

	metered = set(frappe.get_all("Plan Category", filters={"billing_type": "Metered"}, pluck="name"))
	categories = dict(frappe.get_all("Plan", fields=["name", "category"], as_list=True))
	at_source_cost = _plans_billed_at_source_cost()
	found = []
	for segment in active_segments({"enabled": 1}):
		if frappe.utils.flt(segment.locked_rate) > 0 or segment.plan in at_source_cost:
			continue
		if categories.get(segment.plan) in metered and resolve_rate(
			get_catalog_rates("Plan", segment.plan), segment.currency, segment.cluster
		):
			continue
		found.append(
			Violation(
				check="S1",
				team=segment.team,
				currency=segment.currency,
				subject_doctype="Subscription",
				subject=segment.subscription,
				detail=f"Plan {segment.plan} bills nothing: no locked rate and no metered rate in {segment.currency}.",
			)
		)
	return found


def check_subscriptions_name_a_known_region() -> list[Violation]:
	"""Every running subscription with a cluster names a Region, or its metered usage cannot be priced."""
	regions = set(frappe.get_all("Region", pluck="name"))
	subscriptions = frappe.get_all(
		"Subscription", filters={"enabled": 1, "cluster": ["is", "set"]}, fields=["name", "team", "cluster"]
	)
	return [
		Violation(
			check="S4",
			team=subscription.team,
			subject_doctype="Subscription",
			subject=subscription.name,
			detail=f"Cluster {subscription.cluster} is not a Region, so its metered usage cannot be priced.",
		)
		for subscription in subscriptions
		if subscription.cluster not in regions
	]


def check_running_servers_are_billed() -> list[Violation]:
	"""A running server has an open billing segment, unless it is a free trial."""
	from central.signups.trial import is_billing_deferred

	billed = {segment.server_id for segment in active_segments({"server_id": ["is", "set"]})}
	return [
		Violation(
			check="S2",
			team=vm.team,
			subject_doctype="Virtual Machine",
			subject=vm.name,
			detail="Running with no open billing period, so nothing bills it.",
		)
		for vm in frappe.get_all("Virtual Machine", filters={"status": "Running"}, fields=["name", "team"])
		if vm.name not in billed and not is_billing_deferred(vm.name)
	]


def check_terminated_servers_stop_billing() -> list[Violation]:
	"""A terminated server's subscription has no open billing segment, whatever `enabled` says."""
	terminated = frappe.get_all("Virtual Machine", filters={"status": "Terminated"}, pluck="name")
	if not terminated:
		return []
	return [
		Violation(
			check="S3",
			team=segment.team,
			subject_doctype="Subscription",
			subject=segment.subscription,
			detail="Still billing on a terminated server.",
		)
		for segment in active_segments({"server_id": ["in", terminated]})
	]


def check_storage_usage_is_recorded() -> list[Violation]:
	"""Every billed bucket, a server's backup bucket too, that existed yesterday (UTC) has a value for it."""
	from central.billing.revenue.bundled_buckets import billed_storage_subjects
	from central.billing.revenue.usage_ledger import utc_today
	from central.billing.revenue.usage_month_days import subjects_with_day
	from central.services.doctype.service.service import STORAGE_SERVICE

	# Only the buckets billed yesterday: not one made after it ended (UTC), nor a server's paused all day.
	yesterday = utc_today() - datetime.timedelta(days=1)
	read = subjects_with_day(STORAGE_SERVICE, yesterday)
	return [
		Violation(
			check="M1",
			team=bucket.team,
			subject_doctype="Subscription",
			subject=bucket.subscription,
			detail=f"Bucket {subject} has no usage for {yesterday} (UTC). The next reading or the daily estimate fills it.",
		)
		for subject, bucket in billed_storage_subjects(day=yesterday).items()
		if subject not in read
	]


def check_converted_usage_has_a_rate() -> list[Violation]:
	"""Every currency AI is billed in has this month's USD rate: kept, from the rate API, or an earlier kept one."""
	from central.billing.revenue.usage_ledger import utc_today
	from central.services.doctype.service.service import AI_SERVICE
	from central.services.doctype.team_service.team_service import billed_subjects

	month = utc_today().replace(day=1)
	teams = list({service.team for service in billed_subjects(AI_SERVICE).values()})
	currencies = frappe.get_all(
		"Billing Profile",
		filters={"name": ["in", teams or [""]], "currency": ["!=", "USD"]},
		pluck="currency",
		distinct=True,
	)
	return [
		Violation(
			check="M2",
			subject_doctype="Currency",
			subject=currency,
			detail=f"The rate API gave no USD to {currency} rate for {month:%B %Y} and no earlier rate is kept, so AI cannot be billed in {currency}.",
		)
		for currency in currencies
		if not _has_month_rate(currency, month)
	]


def check_public_ipv4_is_billed() -> list[Violation]:
	"""Every billed server that holds a public IPv4 has a price for it in its team's currency and region."""
	from central.billing.revenue.public_ipv4 import find_unbilled_addresses

	return [
		Violation(
			check="M3",
			team=segment.team,
			currency=segment.currency,
			subject_doctype="Virtual Machine",
			subject=segment.server_id,
			detail=detail,
		)
		for segment, detail in find_unbilled_addresses()
	]


def _has_month_rate(currency: str, month: datetime.date) -> bool:
	try:
		month_rate("USD", currency, month)
	except frappe.ValidationError:
		return False
	return True


# --- collection -------------------------------------------------------------------


def check_billed_teams_can_pay() -> list[Violation]:
	"""A team whose run rate its credit does not cover has a way to pay the rest."""
	profiles = _profiles()
	paying = set(frappe.get_all("Payment Method", filters={"status": "Active"}, pluck="team"))
	balances = {
		(w.team, w.currency): frappe.utils.flt(w.balance)
		for w in frappe.get_all("Credit Wallet", fields=["team", "currency", "balance"])
	}
	found = []
	for team, rate in _billed_run_rates().items():
		profile = profiles.get(team) or frappe._dict()
		if team in paying or profile.collection_mode == "Manual Checkout":
			continue
		credit = _credit_at_next_run(team, profile.currency, balances.get((team, profile.currency), 0.0))
		if rate <= credit:
			continue
		found.append(
			Violation(
				check="W1",
				team=team,
				currency=profile.currency,
				subject_doctype="Billing Profile",
				subject=team,
				expected=rate,
				actual=credit,
				detail="Credit left at the next run does not cover a month and the team has no payment method, so its invoice will go unpaid.",
			)
		)
	return found


def _credit_at_next_run(team: str, currency: str | None, balance: float) -> float:
	"""The part of the wallet that has not expired when the next run draws on it."""
	if balance <= 0:
		return 0.0
	next_run = frappe.utils.get_first_day(frappe.utils.nowdate(), d_months=1)
	return sum(
		frappe.utils.flt(lot.remaining)
		for lot in credits.credit_lots(team, currency)
		if not lot.expires_on or frappe.utils.getdate(lot.expires_on) >= next_run
	)


def check_promotional_credit_expires() -> list[Violation]:
	"""Promotional credit carries an expiry date when the policy says it expires."""
	internal = _internal_teams()
	return [
		Violation(
			check="W2",
			team=e.team,
			currency=e.currency,
			subject_doctype="Credit Ledger Entry",
			subject=e.name,
			actual=frappe.utils.flt(e.amount),
			detail="Promotional credit with no expiry date, so it never expires.",
		)
		for e in credits.promotional_credit_without_expiry()
		if e.team not in internal
	]


def check_no_staging_trials_outside_staging() -> list[Violation]:
	"""A team is a staging trial only on a site that creates them."""
	if settings.provision_teams_as_trial():
		return []
	return [
		Violation(
			check="X1",
			team=team,
			subject_doctype="Team",
			subject=team,
			detail="Marked as a staging trial on a site that does not create them: placeholder billing details, no tier.",
		)
		for team in frappe.get_all("Team", filters={"is_staging_trial": 1}, pluck="name")
	]


def check_regions_have_priced_metal() -> list[Violation]:
	"""A region that runs servers has active bare metal with a monthly cost, so its margin is known."""
	priced = set(
		frappe.get_all(
			"Metal Server", filters={"status": "Active", "cost_per_month_inr": [">", 0]}, pluck="region"
		)
	)
	regions = frappe.get_all(
		"Virtual Machine",
		filters={"status": ["not in", ("Terminated", "Failed")]},
		pluck="region",
		distinct=True,
	)
	return [
		Violation(
			check="R1",
			subject_doctype="Region",
			subject=region,
			detail="Runs servers but has no active Metal Server with a monthly cost, so unit economics read 0 cost.",
		)
		for region in regions
		if region not in priced
	]


def check_servers_have_a_known_host() -> list[Violation]:
	"""A live server in a region with bare metal has a host that one of its Metal Servers records."""
	hosts = {}
	for machine in frappe.get_all(
		"Metal Server", filters={"status": "Active"}, fields=["region", "atlas_host_id"]
	):
		hosts.setdefault(machine.region, set()).add(machine.atlas_host_id)

	servers = frappe.get_all(
		"Virtual Machine",
		filters={"status": ["not in", ("Terminated", "Failed")], "region": ["in", list(hosts)]},
		fields=["name", "region", "atlas_host_id"],
		order_by="name asc",
	)
	unplaced = {}
	for server in servers:
		if not server.atlas_host_id or server.atlas_host_id not in hosts[server.region]:
			unplaced.setdefault(server.region, []).append(server.name)
	# One row per region: a region with no linked machine would otherwise alert once per server.
	# The gap is the region's metal, not any one team's, so the row carries no team.
	return [
		Violation(
			check="R2",
			subject_doctype="Region",
			subject=region,
			actual=len(names),
			detail=_unplaced_detail(names),
		)
		for region, names in unplaced.items()
	]


def _unplaced_detail(names: list[str]) -> str:
	examples = ", ".join(names[:5])
	return f"{len(names)} server(s) run on no known Metal Server, so machine profitability leaves them out. For example: {examples}."


def check_teams_were_invoiced() -> list[Violation]:
	"""Every team the run could not invoice is named, with the error that stopped it."""
	failed = frappe.get_all(
		"Billing Run Team", filters={"outcome": "Failed"}, fields=["name", "team", "period_end", "reason"]
	)
	return [
		Violation(
			check="B6",
			team=row.team,
			subject_doctype="Billing Run Team",
			subject=row.name,
			detail=f"No invoice for the month ending {row.period_end}: {row.reason}",
		)
		for row in failed
	]


def check_billed_teams_have_a_tax_profile() -> list[Violation]:
	"""A billed Indian team with no Tax Profile pays default GST, so an operator checks it for SEZ or TDS."""
	billed = set(frappe.get_all("Subscription", filters={"enabled": 1}, pluck="team", distinct=True))
	missing = billed - set(frappe.get_all("Tax Profile", pluck="team")) - _internal_teams()
	indian = frappe.get_all(
		"Billing Profile",
		filters={"name": ["in", list(missing) or [""]]},
		or_filters={"country": INDIA, "currency": "INR"},
		pluck="name",
	)
	return [
		Violation(
			check="B8",
			team=team,
			subject_doctype="Team",
			subject=team,
			detail="This Indian team has no Tax Profile. Its invoices take GST at the default rate.",
		)
		for team in sorted(indian)
	]


def get_manual_setup_gaps() -> list[Violation]:
	"""The Billing Settings values only an operator can fill in. Billing never guesses them."""
	return check_operator_alerts_have_a_destination() + check_accounting_setup()


def check_operator_alerts_have_a_destination() -> list[Violation]:
	"""Operator alerts need a Raven channel or an email address, set by hand in Billing Settings."""
	values = frappe.get_cached_doc("Billing Settings")
	if (values.raven_site_url and values.raven_channel_id) or values.operator_alert_emails:
		return []
	return [
		Violation(
			check="B7",
			subject_doctype="Billing Settings",
			subject="Billing Settings",
			detail="Operator alerts reach nobody. Set the Raven details or Alert Email Addresses.",
		)
	]


def check_billing_run_is_moving() -> list[Violation]:
	"""The closed month's run has started, and no draft it owes waits hours to be collected."""
	from central.billing.revenue.invoicing.run import billing_period

	_, period_end = billing_period()
	if not_started := _unstarted_run(period_end):
		return not_started

	run = frappe.db.get_value(
		"Billing Run", str(period_end), ["teams", "drafted", "started_at"], as_dict=True
	)
	stalled_since = frappe.utils.add_to_date(None, hours=-STALLED_HOURS)
	if run and run.teams and not run.drafted and run.started_at and run.started_at < stalled_since:
		return [
			Violation(
				check="B5",
				subject_doctype="Billing Run",
				subject=str(period_end),
				detail=f"The billing run started over {STALLED_HOURS} hours ago and has drafted no invoice. Run draft_monthly_invoices.",
			)
		]

	# The hourly sweep collects a draft within the hour; three hours means the run stopped.
	waiting = frappe.db.count(
		"Invoice",
		[
			*unissued_filters(),
			["period_end", "<=", period_end],
			["hold_reason", "is", "not set"],
			["creation", "<", stalled_since],
		],
	)
	if not waiting:
		return []
	return [
		Violation(
			check="B5",
			subject_doctype="Billing Run",
			subject=str(period_end),
			detail=f"{waiting} draft invoice(s) waited over {STALLED_HOURS} hours to be collected. Check the billing workers and the Error Log.",
			actual=waiting,
		)
	]


def _unstarted_run(period_end) -> list[Violation]:
	"""The closed month had billing, its draft tick has fired, and its run has no record."""
	from central.billing.revenue.invoicing.run import has_draft_tick_passed

	had_billing = frappe.db.exists("Subscription", {"start_date": ["<=", period_end]})
	if not had_billing or not has_draft_tick_passed() or frappe.db.exists("Billing Run", str(period_end)):
		return []
	return [
		Violation(
			check="B5",
			subject_doctype="Billing Run",
			subject=str(period_end),
			detail="The monthly billing run for this month has not started.",
		)
	]


CHECKS = {
	"B1": ("Billing currency matches the country", check_currency_matches_country),
	"B2": ("Payment methods are in the billing currency", check_mandates_in_billing_currency),
	"B3": ("Billed teams can be invoiced", check_billed_teams_are_invoiceable),
	"B4": ("Accounting setup is complete", check_accounting_setup),
	"B5": ("The billing run is moving", check_billing_run_is_moving),
	"T1": ("Spend fits the trust tier", check_spend_within_tier),
	"T2": ("Servers fit the trust tier", check_servers_within_tier),
	"T3": ("Tier changes are recorded", check_tier_changes_are_recorded),
	"T4": ("Trust tiers list an AI plan", check_tiers_list_an_ai_plan),
	"B6": ("The run invoiced every team it could", check_teams_were_invoiced),
	"B7": ("Operator alerts have a destination", check_operator_alerts_have_a_destination),
	"B8": ("Billed Indian teams have a Tax Profile", check_billed_teams_have_a_tax_profile),
	"S1": ("Running subscriptions are priced", check_subscriptions_are_priced),
	"S2": ("Running servers are billed", check_running_servers_are_billed),
	"S3": ("Terminated servers stop billing", check_terminated_servers_stop_billing),
	"S4": ("Subscriptions name a known region", check_subscriptions_name_a_known_region),
	"M1": ("Storage usage is read daily", check_storage_usage_is_recorded),
	"M2": ("Converted usage has an exchange rate", check_converted_usage_has_a_rate),
	"M3": ("Public IPv4 is billed", check_public_ipv4_is_billed),
	"M4": ("Lower usage values have a credit note", usage_correction_checks.check_credit_due_corrections),
	"M5": ("Billed usage days name their evidence", usage_retention.check_billed_days_name_a_report),
	"M6": ("Usage report bodies are intact", usage_retention.check_report_bodies_are_intact),
	"M7": ("Reissued usage corrections are settled", usage_correction_checks.check_reissued_corrections),
	"M8": ("Metered days carry their derivation", usage_evidence.check_days_carry_a_derivation),
	"W1": ("Billed teams can pay", check_billed_teams_can_pay),
	"W2": ("Promotional credit expires", check_promotional_credit_expires),
	"X1": ("No staging trials outside staging", check_no_staging_trials_outside_staging),
	"R1": ("Regions with servers have priced bare metal", check_regions_have_priced_metal),
	"R2": ("Servers run on a known Metal Server", check_servers_have_a_known_host),
}
