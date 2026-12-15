# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Phase 1 (heavy): reconcile-if-stale, then draft — one team at a time.

Per team/subscription, compute day-weighted fixed lines (from Subscription
Change rate-snapshot segments) plus metered overage, apply the commitment
adjustment, and create an `Outstanding` invoice. Idempotent per (team, period) — and idempotent
*under concurrency*, which is a different and stronger claim (ADR 0018).

The "does an invoice already exist?" read below is a fast path, not the guarantee.
The guarantee is the unique index on `Invoice.period_key`: two workers that both
read "no invoice" and both insert will see one succeed and the other take a
DuplicateEntryError, which `_insert_invoice` translates back into "the other worker
billed this period". Without it the read-then-insert is a time-of-check /
time-of-use gap, and `generate_draft_invoices` enqueues one job *per team* — so a
scheduler double-fire or a manual run overlapping the cron double-billed the team.
"""

import time

import frappe

from central.billing import settings
from central.billing.catalog import commitments
from central.billing.doctype.billing_profile.billing_profile import get_billing_currency, get_billing_team
from central.billing.doctype.billing_run_team.billing_run_team import (
	BELOW_MINIMUM,
	INVOICED,
	NOTHING_TO_BILL,
	has_same_outcome,
	record_outcome,
)
from central.billing.revenue.invoicing.lines import compute_line_items, team_line_items
from central.billing.states import record_team_event


def _live_invoice(team: str, period_start, period_end, for_update: bool = False) -> str | None:
	"""The team's existing live (non-cancelled) invoice for this period, if any.

	`for_update` is how the loser of an insert race finds the winner: a locking read
	sees the latest committed row, while a plain one is answered from the snapshot
	this transaction started with — which predates the winner's commit.
	"""
	return frappe.db.get_value(
		"Invoice",
		{
			"team": team,
			"period_start": period_start,
			"period_end": period_end,
			"status": ["!=", "Cancelled"],
		},
		"name",
		for_update=for_update,
	)


def _resource_project_map(team: str) -> dict:
	"""server_id/service_subject -> (project, project_title) for the team's resources
	tagged into an *enabled* Project.

	Only resources tagged into one of the team's enabled Projects appear; anything
	absent — never tagged, or tagged into a disabled or another team's project — is
	untagged on the invoice. Purely a labelling concern now: every line still bills on
	the team's one consolidated invoice, whatever it maps to here.
	"""
	projects = frappe.get_all("Project", filters={"team": team, "enabled": 1}, fields=["name", "title"])
	titles = {p.name: p.title for p in projects}
	rows = frappe.get_all(
		"Subscription",
		filters={"team": team},
		fields=["server_id", "service_subject", "project"],
	)
	out = {}
	for r in rows:
		if not r.project or r.project not in titles:
			continue
		resource_id = r.server_id or r.service_subject
		if resource_id:
			out[resource_id] = (r.project, titles[r.project])
	return out


def _tag_projects(lines: list[dict], team: str) -> None:
	"""Stamp each billable line with the Project its resource is tagged into, if any.

	Mutates `lines` in place — a stored fact at generation time (real invoice) or at
	read time (a live forecast), never a live Link a caller has to re-resolve. Called
	from the one place every line passes through (`_rate`), so a real Invoice Line
	Item and a projected one are tagged identically.
	"""
	resource_project = _resource_project_map(team)
	if not resource_project:
		return
	for line in lines:
		tag = resource_project.get(line.get("subscription_resource"))
		if tag:
			line["project"], line["project_title"] = tag


# Frappe surfaces a unique-key conflict two ways: UniqueValidationError from its own
# pre-insert check, and DuplicateEntryError when the write reaches the database first.
# Under real concurrency both occur, so both mean the same thing here.
_ALREADY_BILLED = (frappe.UniqueValidationError, frappe.DuplicateEntryError)

_INSERT_SAVEPOINT = "invoice_insert"


def _insert_invoice(payload: dict) -> str:
	"""Insert the draft, or yield to the worker that got there first.

	A unique-key conflict here is not an error — it is the index doing its job. Another
	worker billed this (team, period) between our check and our insert; its invoice is
	the invoice, and we return it rather than billing the team a second time.

	Clearing the failed insert is a rollback to a savepoint, not a blanket one: the
	inline run bills many teams in a single transaction, and losing a race on this
	team must not discard the teams already drafted. The transaction therefore
	survives — so the read that finds the winner has to lock, or it would be
	answered from a snapshot taken before the winner committed.
	"""
	frappe.db.savepoint(_INSERT_SAVEPOINT)
	try:
		return frappe.get_doc(payload).insert(ignore_permissions=True).name
	except _ALREADY_BILLED:
		frappe.db.rollback(save_point=_INSERT_SAVEPOINT)
		existing = _live_invoice(
			payload["team"],
			payload["period_start"],
			payload["period_end"],
			for_update=True,
		)
		if not existing:
			raise  # a conflict on some other unique key — don't swallow it
		frappe.logger("billing").info(
			f"({payload['team']}, {payload['period_start']}) was billed concurrently as "
			f"{existing} — yielding to it"
		)
		return existing


def reconcile_subscription(subscription_doc):
	"""Refresh the current period's metered figures from the cluster manager if stale.

	Agentless (ADR 0006): Central wrote the event-log segments itself at provision
	time, so in the common case they're already local and this is a no-op. A real
	refresh would read live usage from the cluster manager; wired here as the seam,
	exercised by the reconciliation job.
	"""
	return False  # not stale — use what Central already recorded


def generate_draft_invoice(subscription: str, period_start, period_end):
	"""Reconcile-then-draft one subscription. Idempotent per (subscription, period).

	Returns the (existing or newly created) invoice name, or None when the
	subscription had no billable runtime in the period.
	"""
	sub = frappe.get_doc("Subscription", subscription)
	reconcile_subscription(sub)

	# Keyed on the TEAM, not the subscription: a team gets one consolidated bill per
	# period across every subscription and cluster it runs (the same grain
	# generate_team_invoice bills at, and the grain the unique index enforces).
	existing = _live_invoice(sub.team, period_start, period_end)
	if existing:
		return existing

	rated = rate_subscription_period(subscription, period_start, period_end)
	if not rated:
		return None

	name = _insert_invoice(rated.payload)
	commitments.mark_breached(rated.commitment)
	return name


def _rate(team: str, lines: list[dict], period_start, period_end):
	"""Price a set of billable lines into an invoice payload. Reads only.

	The arithmetic every draft shares: gross subtotal, the commitment adjustment,
	tax on the adjusted base, and what we expect to actually collect. Nothing here
	writes, so the same call answers "what will this period cost?" for a period that
	has not happened yet.

	Every line passes through here on its way onto an invoice — real or projected —
	so this is also the one place a line is tagged with the Project its resource
	belongs to (`_tag_projects`), keeping a real Invoice Line Item and a forecast
	line tagged identically.

	Returns the payload alongside the commitment verdict that shaped it. The verdict
	is handed back rather than acted on because marking a commitment breached is a
	write, and this function does not do those.
	"""
	from central.billing.catalog.trials import invoice_type_for
	from central.billing.revenue.tax import resolve_tax

	_tag_projects(lines, team)
	subtotal = frappe.utils.flt(sum(line["amount"] for line in lines), 2)
	# Commitment (#30 discount / #31 clawback) adjusts the taxable base; subtotal
	# stays gross. Discount reduces it; a breach clawback adds the repaid discount.
	commitment = commitments.resolve_commitment(team, lines, period_start)
	discount = commitment["discount"]
	clawback = commitment["clawback"]
	partner_discount_percent, partner_discount = _partner_discount(team, lines, discount)
	taxable_base = frappe.utils.flt(subtotal - discount - partner_discount + clawback, 2)
	currency = get_billing_currency(team, period_start)
	tax = resolve_tax(team, taxable_base)
	total = frappe.utils.flt(taxable_base + tax["output_tax_amount"], 2)
	# expected_collection = total - tds (credits reduce it further at open).
	expected = frappe.utils.flt(total - tax["tds_amount"], 2)

	return frappe._dict(
		commitment=commitment,
		# The single branch point: an entry-tier (free/trial) team's invoice is a
		# cost_report — computed identically, but a true cost rather than a bill.
		payload={
			"doctype": "Invoice",
			"team": team,
			"invoice_type": invoice_type_for(team),
			"status": "Outstanding",
			"period_start": period_start,
			"period_end": period_end,
			"currency": currency,
			"items": lines,
			"subtotal": subtotal,
			"commitment_discount": discount,
			"commitment_clawback": clawback,
			"partner_discount_percent": partner_discount_percent,
			"partner_discount": partner_discount,
			"output_tax_type": tax["output_tax_type"],
			"output_tax_rate": tax["output_tax_rate"],
			"output_tax_amount": tax["output_tax_amount"],
			"zero_rating_reason": tax["zero_rating_reason"],
			"customer_gstin": tax["customer_gstin"],
			"tds_applicable": tax["tds_applicable"],
			"tds_rate": tax["tds_rate"],
			"tds_amount": tax["tds_amount"],
			"total": total,
			"credit_applied": 0,
			"expected_collection": expected,
			"amount_paid": 0,
		},
	)


def _partner_discount(team: str, lines: list[dict], commitment_discount: float) -> tuple[float, float]:
	"""The tier discount of a partner team on its own invoice, as (percent, amount). Central
	Settings decides which lines it covers. A credit purchase never comes here."""
	from central.identity.doctype.team.partner import get_partner_discount_terms

	terms = get_partner_discount_terms(team)
	if not terms:
		return 0.0, 0.0

	covered = [line for line in lines if _is_partner_discounted(line, terms)]
	base = sum(line["amount"] for line in covered) - _commitment_share(lines, covered, commitment_discount)
	return terms.percent, frappe.utils.flt(base * terms.percent / 100, 2)


def _is_partner_discounted(line: dict, terms) -> bool:
	if terms.is_plan_lines_only and line.get("resource_type") != commitments.BUNDLE:
		return False
	return terms.is_paid_customer_usage_discounted or not line.get("customer_team")


def _commitment_share(lines: list[dict], covered: list[dict], commitment_discount: float) -> float:
	"""The part of the commitment discount that falls on the covered lines. The commitment
	discounts plan lines at one rate, so a line is never discounted on the full amount twice."""
	plan_spend = commitments.fixed_bundle_spend(lines)
	if not plan_spend:
		return 0.0
	return commitment_discount * commitments.fixed_bundle_spend(covered) / plan_spend


def rate_subscription_period(subscription: str, period_start, period_end, explain: bool = False):
	"""What one subscription's cluster would bill the team for the period. Reads only.

	Returns None when there was no billable runtime.
	"""
	from central.billing.revenue.metering import metered_line_items

	sub = frappe.get_doc("Subscription", subscription)
	cluster = frappe.db.get_value("Virtual Machine", sub.server_id, "region") if sub.server_id else None
	lines = compute_line_items(sub.team, cluster, period_start, period_end, explain=explain)
	lines += metered_line_items(sub.team, cluster, period_start, period_end, explain=explain)
	if not lines:
		return None
	return _rate(sub.team, lines, period_start, period_end)


def team_clusters(team: str) -> list[str]:
	"""Every cluster the team runs a server or a team-level service in, resolved in one pass."""
	subscriptions = frappe.get_all("Subscription", filters={"team": team}, fields=["server_id", "cluster"])
	server_ids = [s.server_id for s in subscriptions if s.server_id]
	servers = frappe.get_all("Virtual Machine", filters={"name": ["in", server_ids]}, pluck="region")
	services = [s.cluster for s in subscriptions if not s.server_id]
	return sorted({c for c in (*servers, *services) if c})


def rate_team_period(
	team: str,
	period_start,
	period_end,
	metered: list[dict] | None = None,
	explain: bool = False,
	changes=None,
):
	"""What the team would bill for the period, across every cluster. Reads only.

	The rating half of `generate_team_invoice` — same lines, same commitment, same
	tax, no insert. Returns None when the team has nothing billable.

	`metered` replaces the metered lines rather than adding to them. The run leaves it
	unset and bills the rollups that landed; a projection supplies estimated usage,
	because a period that has not happened has no rollups and would otherwise be rated
	as though the team used nothing.
	"""
	from central.billing.revenue.metering import metered_line_items_for_clusters

	# Read the team once, not once per cluster: team_line_items pulls every
	# subscription's fixed lines in one pass, and the metered rollups for all the
	# team's clusters come back in a single query.
	lines = team_line_items(team, period_start, period_end, explain=explain, changes=changes)
	if metered is None:
		lines += metered_line_items_for_clusters(
			team, team_clusters(team), period_start, period_end, explain=explain
		)
	else:
		lines += list(metered)
	lines += _paid_customer_lines(team, period_start, period_end, explain)
	if not lines:
		return None
	return _rate(team, lines, period_start, period_end)


def _paid_customer_lines(team: str, period_start, period_end, explain: bool = False) -> list[dict]:
	"""The lines of each customer team this partner team pays for in the period. Each line names
	its customer, so the partner's invoice shows what every customer cost."""
	from central.billing.revenue.metering import metered_line_items_for_clusters

	lines = []
	for customer in _get_paid_customers(team, period_start, period_end):
		customer_lines = team_line_items(customer.name, period_start, period_end, explain=explain)
		customer_lines += metered_line_items_for_clusters(
			customer.name, team_clusters(customer.name), period_start, period_end, explain=explain
		)
		for line in customer_lines:
			line["customer_team"], line["customer_title"] = customer.name, customer.team_name
		lines += customer_lines
	return lines


def _get_paid_customers(team: str, period_start, period_end) -> list:
	"""The customer teams whose usage this team pays for, for the whole period."""
	link = frappe.qb.DocType("Partner Link")
	customer = frappe.qb.DocType("Team")
	return (
		frappe.qb.from_(link)
		.join(customer)
		.on(customer.name == link.customer_team)
		.select(customer.name, customer.team_name)
		.where(
			(link.partner_team == team)
			& (link.partner_pays_from <= period_start)
			& (link.partner_pays_until.isnull() | (link.partner_pays_until >= period_end))
		)
	).run(as_dict=True)


def _generate_team_invoice(team: str, period_start, period_end):
	"""One consolidated invoice per team per period, across every cluster it runs in.

	A team that runs instances in several regions should see a SINGLE invoice, not
	one per region — so this aggregates the day-weighted fixed lines plus metered
	overage from all of the team's clusters into one Invoice. Idempotent per (team,
	period) — including under concurrency, which the read below cannot deliver on
	its own. `generate_draft_invoices` enqueues one job per team, so two workers
	could both read "no invoice" and both insert; the unique index on `period_key`
	is what stops the team being billed twice for the same period (ADR 0018).
	"""
	existing = _live_invoice(team, period_start, period_end)
	if existing:
		record_outcome(team, period_end, INVOICED, invoice=existing)
		return existing

	# A partner that pays for the team bills the team's usage on the partner's own invoice.
	billing_team = get_billing_team(team, period_start)
	if billing_team != team:
		record_outcome(team, period_end, NOTHING_TO_BILL, reason=f"Paid by partner {billing_team}.")
		return None

	rated = rate_team_period(team, period_start, period_end)
	if not rated:
		record_outcome(team, period_end, NOTHING_TO_BILL, reason="Nothing billable in this month.")
		return None
	if is_below_minimum(rated.payload):
		_forgive(team, period_end, rated.payload)
		return None
	rated.payload["partner_team"] = frappe.db.get_value(
		"Partner Link", {"customer_team": team, "status": "Active"}, "partner_team"
	)

	name = _insert_invoice(rated.payload)
	commitments.mark_breached(rated.commitment)
	record_outcome(team, period_end, INVOICED, invoice=name)
	record_team_event(team, "Invoice Generated", "Invoice", reason=name, amount=rated.payload["total"])
	return name


def is_below_minimum(payload: dict) -> bool:
	"""Whether the month totals less than the smallest amount worth invoicing in its currency."""
	return frappe.utils.flt(payload["total"]) < settings.minimum_invoice_amount(payload["currency"])


def _forgive(team: str, period_end, payload: dict) -> None:
	"""Write off a month below the minimum. No invoice is made, and the amount stays on record."""
	reason = (
		f"{payload['currency']} {payload['total']} is below the minimum invoice amount and was written off."
	)
	if has_same_outcome(team, period_end, BELOW_MINIMUM, reason):
		return
	record_outcome(team, period_end, BELOW_MINIMUM, reason=reason)
	record_team_event(
		team, "Invoice Skipped Below Minimum", "Invoice", reason=reason, amount=payload["total"]
	)


_INVOICE_DEADLOCK_RETRIES = 5


def generate_team_invoice(team: str, period_start, period_end):
	"""Generate one team's invoice, yielding cleanly when concurrent workers contend.

	The unique period key still decides the winner. A database deadlock is merely the
	lock manager picking a loser before that key can report the winner, so retry it and
	return the already-created invoice just like a duplicate-key race.
	"""
	for attempt in range(_INVOICE_DEADLOCK_RETRIES):
		try:
			return _generate_team_invoice(team, period_start, period_end)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			if attempt == _INVOICE_DEADLOCK_RETRIES - 1:
				existing = _live_invoice(team, period_start, period_end, for_update=True)
				if existing:
					return existing
				raise
			time.sleep(0.05 * (attempt + 1))
