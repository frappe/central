# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""What billing will do to one team, next period.

The engine does not model billing. It calls the same two decision functions the
monthly run calls — `rate_team_period` to price the period and `dunning_schedule` to
lay out the escalation ladder — and stops before the effects. Whatever the run would
charge, this reports; whatever the run would do about non-payment, this dates.

Two things it deliberately does not do. It never asserts whether a card will succeed,
so the collection calendar is given as *both* branches: settled on the payment date, and
the full ladder if nothing is ever paid. And it never writes, which is a database
guarantee rather than a convention — see `guard`.
"""

import frappe

from central.billing.doctype.invoice.invoice import owed_filters, unissued_filters
from central.billing.projection import behaviour, estimate, outcomes, state
from central.billing.projection import events as injected
from central.billing.projection.basis import MEASURED, mark, split_totals
from central.billing.projection.guard import read_only
from central.billing.revenue.dunning import (
	LADDER_FIELDS,
	dunning_policy,
	dunning_schedule,
	get_ladder_dates_by_invoice,
	get_opening_ladder_dates,
)
from central.billing.revenue.invoicing.generate import get_unbilled_start, rate_team_period, team_clusters


def project(
	team: str,
	period_start,
	period_end,
	today=None,
	mode: str = outcomes.DERIVED,
	assume: str | None = None,
	events: list | None = None,
	guarded: bool = True,
	recorder=None,
	source=None,
) -> dict:
	"""Project one team over one period. Reads only; returns plain data.

	`recorder` and `source` are the record-and-replay seam: a recorder captures every
	read so the projection can later be replayed against frozen inputs, and a source
	answers reads from such a recording instead of the database. Both are accepted and
	unused here so that adding the regression harness does not have to reshape the
	engine.
	"""
	with read_only(strict=guarded):
		return _project(team, period_start, period_end, today, mode, assume, events)


def _project(
	team: str,
	period_start,
	period_end,
	today=None,
	mode: str = outcomes.DERIVED,
	assume=None,
	events: list | None = None,
) -> dict:
	today = frappe.utils.getdate(today or frappe.utils.nowdate())
	end = frappe.utils.getdate(period_end)
	# The run starts the period on the day after a cut, so the forecast does too.
	start = get_unbilled_start(team, frappe.utils.getdate(period_start), end)

	invoice = _rated_invoice(team, start, end, today, events) if start else None
	currency = frappe.db.get_value("Billing Profile", team, "currency")
	calendar = injected.apply_declines(_calendar(team, end, today), team, events)
	unissued = get_unissued(team, end)

	# Derived findings are read off the amount we would actually try to collect, not the
	# headline total: credits and withholding both change what the gateway is asked for.
	collectable = invoice["expected_collection"] if invoice else 0.0
	largest = get_largest_charge(collectable, unissued)
	credits_due = collectable + unissued["collectable"]
	findings = (
		outcomes.derive(team, largest, currency, calendar["due_on"], today, credits_due=credits_due)
		if mode == outcomes.DERIVED
		else []
	)

	return {
		"team": team,
		"period_start": str(start or frappe.utils.getdate(period_start)),
		"period_end": str(end),
		# Invoices already bill or forgive the last day of the period, so the run bills nothing more.
		"is_billed": not start,
		"as_of": str(today),
		"currency": currency,
		"invoice": invoice,
		"unissued": unissued,
		"calendar": calendar,
		"outcome": outcomes.verdict(mode, findings, assume),
		"in_flight": _in_flight(team, today),
		"injected_events": injected.timeline(events),
		"refused": injected.refusals(team, events),
		# "Suspended on the 12th" means one thing for a team that has never missed a
		# payment and the opposite for one that is late every month.
		"behaviour": behaviour.with_verdict(team, on=today),
	}


def get_unissued(team: str, period_end) -> dict:
	"""The team's drafts that the run opens before the invoice of the period that ends on `period_end`.

	A cut that a waiver or a re-rating reissued, and an earlier month-end draft that a hold keeps, have no
	due date yet. `collect_due_invoices` runs hourly over invoices that end by the month that just closed,
	so its first sweep after the month opens them before the 08:00 draft tick makes the month-end invoice,
	and they take the credits first. `drafts` holds what each collects after TDS (`collectable`) and its
	GST (`gst`), in the order the sweep opens them, and `collectable` and `gst` are their sums."""
	rows = frappe.get_all(
		"Invoice",
		filters=[
			*unissued_filters(),
			["team", "=", team],
			["invoice_type", "=", "Billable"],
			["period_end", "<=", period_end],
		],
		fields=["expected_collection", "output_tax_amount"],
		order_by="name asc",
	)
	drafts = [
		{
			"collectable": frappe.utils.flt(row.expected_collection),
			"gst": frappe.utils.flt(row.output_tax_amount),
		}
		for row in rows
	]
	return {
		"collectable": frappe.utils.flt(sum(draft["collectable"] for draft in drafts), 2),
		"gst": frappe.utils.flt(sum(draft["gst"] for draft in drafts), 2),
		"drafts": drafts,
	}


def get_largest_charge(collectable: float, unissued: dict) -> float:
	"""The largest charge before credit: the invoice that collects `collectable`, or one of the unissued
	drafts (`get_unissued`). The run charges each on its own, so when any charge is more than a limit,
	the largest charge is more than it too."""
	return max([frappe.utils.flt(collectable), *(draft["collectable"] for draft in unissued["drafts"])])


def _rated_invoice(team: str, start, end, today, events: list | None) -> dict | None:
	"""The invoice the run would draft from `start` to `end`, with the lines an injected event made marked."""
	metered = estimate.metered_lines(team, team_clusters(team), start, end, today=today)
	rated = rate_team_period(
		team,
		start,
		end,
		metered=metered,
		explain=True,
		changes=injected.merged_changes(events, start, end),
	)
	invoice = _invoice(rated)
	if invoice and events:
		# A line that only exists because somebody invented an event is not a
		# measurement, and the totals must not let it read as one.
		injected.mark_assumed(invoice["lines"], events, start)
		invoice.update(split_totals(invoice["lines"]))
	return invoice


def _invoice(rated) -> dict | None:
	"""The projected invoice, with its lines' provenance carried into the totals."""
	if not rated:
		return None

	# Fixed lines come off the real line engine as facts: the rate is locked and the
	# days are arithmetic. Only metering had to be inferred, and it labelled itself.
	lines = mark(rated.payload["items"], MEASURED)
	totals = split_totals(lines)
	payload = rated.payload
	return {
		"lines": lines,
		"subtotal": payload["subtotal"],
		"commitment_discount": payload["commitment_discount"],
		"commitment_clawback": payload["commitment_clawback"],
		"output_tax_type": payload["output_tax_type"],
		"output_tax_rate": payload["output_tax_rate"],
		"output_tax_amount": payload["output_tax_amount"],
		"zero_rating_reason": payload.get("zero_rating_reason"),
		"tds_amount": payload["tds_amount"],
		"total": payload["total"],
		"expected_collection": payload["expected_collection"],
		"invoice_type": payload["invoice_type"],
		"has_waivers": bool(payload["waivers"]),
		# Never a bare total: a bill that is part guesswork must not read like a bill.
		"measured": totals["measured"],
		"estimated": totals["estimated"],
		"has_estimates": totals["has_estimates"],
	}


def _opens_on(period_end):
	"""The day the run would open this period's invoice.

	Drafting fires on the 1st after the period closes, because a month billed in
	arrears is not closed until it ends.
	"""
	return frappe.utils.add_days(frappe.utils.getdate(period_end), 1)


def _calendar(team: str, period_end, today) -> dict:
	"""Both branches of what happens next, dated.

	The fork is the point of the thing: an operator asking "what happens to this team"
	wants to see settlement *and* escalation side by side, not one of them behind a
	mode switch. Neither branch is asserted here — `outcomes.verdict` marks which arm
	the team's state entails, if either, and both are rendered regardless.
	"""
	opens_on = _opens_on(period_end)
	dates = get_opening_ladder_dates(team, opens_on)
	return {
		"opens_on": str(opens_on),
		"due_on": str(dates.retry_until),
		# Collection charges on the payment date, the ladder's anchor.
		"if_paid_on_time": [{"date": str(dates.anchor), "stage": "Settled"}],
		"if_never_paid": _ladder(dates),
	}


def _ladder(dates, policy=None) -> list[dict]:
	"""The escalation ladder as plain dated rows."""
	return [
		{
			"date": str(s.date),
			"stage": s.stage,
			"day": s.day,
			**({"attempt": s.attempt} if s.get("attempt") else {}),
		}
		for s in dunning_schedule(dates, policy or dunning_policy())
	]


def _in_flight(team: str, today) -> list[dict]:
	"""Invoices already unpaid, and where their ladders have got to.

	A projection that only laddered the invoice it just priced would miss the urgent
	case entirely — a team mid-escalation on last month's bill. These carry their real
	`dunning_starts_on`, so a clock we deferred because *our* collection failed is
	honoured rather than counted against the customer.
	"""
	unpaid = frappe.get_all(
		"Invoice",
		filters=[
			*owed_filters(),
			["team", "=", team],
			["invoice_type", "=", "Billable"],
			["expected_collection", ">", 0],
		],
		fields=[
			"name",
			*LADDER_FIELDS,
			"expected_collection",
			"currency",
		],
		order_by="due_date asc",
	)

	out = []
	ladders = get_ladder_dates_by_invoice(unpaid)
	for inv in unpaid:
		dates = ladders[inv.name]
		out.append(
			{
				"invoice": inv.name,
				"status": inv.status,
				"currency": inv.currency,
				"outstanding": inv.expected_collection,
				"due_date": str(inv.due_date),
				"clock_starts_on": str(dates.anchor),
				"clock_deferred": dates.is_deferred,
				"ladder": _ladder(dates),
				"days_in": (today - dates.anchor).days,
			}
		)
	return out


def project_months(
	team: str,
	start,
	months: int = 1,
	today=None,
	mode: str = outcomes.DERIVED,
	assume: str | None = None,
	events: list | None = None,
) -> dict:
	"""Roll a team forward month by month, carrying what each month changes.

	This is the question a single-period projection cannot answer: not "what is the
	September bill" but "when does this team run out". Each month is priced, settled
	against the wallet the previous months left behind, escalated if it goes unpaid,
	and the consequences carried into the next — which is how a projection arrives at
	"credits run dry in month three, suspended in month four" rather than reporting a
	comfortable balance every month because it re-read today's.
	"""
	with read_only():
		return _project_months(team, start, months, today, mode, assume, events)


def _project_months(team, start, months, today=None, mode=outcomes.DERIVED, assume=None, events=None) -> dict:
	today = frappe.utils.getdate(today or frappe.utils.nowdate())
	carried = state.seed(team, today)
	period_start = frappe.utils.get_first_day(start)
	# The drafts open once, after the first month, so only that month draws them.
	unissued = get_unissued(team, frappe.utils.get_last_day(period_start))

	periods = []
	for _ in range(max(1, frappe.utils.cint(months))):
		period_end = frappe.utils.get_last_day(period_start)
		periods.append(
			_roll_one(team, carried, period_start, period_end, today, mode, assume, events, unissued)
		)
		period_start = frappe.utils.add_days(period_end, 1)
		unissued = None

	return {
		"team": team,
		"as_of": str(today),
		"currency": carried.currency,
		"months": periods,
		"injected_events": injected.timeline(events),
		"refused": injected.refusals(team, events, state=carried),
		"ends": {
			"balance": carried.wallet().balance,
			"standing": carried.standing,
			"suspended_on": str(carried.suspended_on) if carried.suspended_on else None,
			"tier_cap": carried.tier_cap(team),
		},
		"events": carried.events,
	}


def _roll_one(
	team, carried, period_start, period_end, today, mode, assume, events=None, unissued=None
) -> dict:
	"""One month, against the state the months before it left behind."""
	_land_top_ups(carried, events, period_start, period_end)

	# Promotional credit dies on its date whether or not anyone spent it. Sweep at the
	# start of the month, not the end: a grant expiring on the 30th is the customer's to
	# spend right up to the 30th, and destroying it before the month it covers would
	# under-credit them by a whole period.
	carried.expire_credits(frappe.utils.add_days(period_start, -1))
	drawn = _draw_unissued(carried, unissued, period_end)

	# A suspended resource is stopped, and a stopped resource is not billed on. The
	# accrual ends at the suspension, not at the end of the projection.
	if carried.suspended:
		return {
			"period_start": str(period_start),
			"period_end": str(period_end),
			"suspended": True,
			"invoice": None,
			"unissued": drawn,
			"settlement": None,
			"calendar": None,
			"outcome": None,
		}

	start = get_unbilled_start(team, period_start, period_end)
	invoice = _rated_invoice(team, start, period_end, today, events) if start else None
	calendar = _calendar(team, period_end, today)

	settlement = _settle(carried, invoice, period_start, calendar, mode, assume)
	findings = _roll_findings(team, carried, settlement, unissued, drawn, calendar, today, mode)
	verdict = outcomes.verdict(mode, findings, assume)
	_suspend_if_unpaid(carried, settlement, drawn, verdict, calendar)

	return {
		"period_start": str(start or period_start),
		"period_end": str(period_end),
		"suspended": False,
		"invoice": invoice,
		"unissued": drawn,
		"settlement": settlement,
		"calendar": calendar,
		"outcome": verdict,
		"balance_after": carried.wallet().balance,
		"standing": carried.standing,
	}


def _land_top_ups(carried, events: list | None, period_start, period_end) -> None:
	"""Money an operator says arrives lands before the month is settled, so the wallet it
	is meant to rescue actually has it when the bill is drawn."""
	for top_up in injected.top_ups(events):
		if period_start <= top_up["on_date"] <= period_end:
			carried.wallet(top_up["currency"]).credit(top_up["amount"])
			carried.events.append(
				{"date": str(top_up["on_date"]), "event": "Topped up", "amount": top_up["amount"]}
			)


def _draw_unissued(carried, unissued: dict | None, period_end) -> dict | None:
	"""Draw the projected wallet for the drafts the run opens before this month's invoice (`get_unissued`).

	None when there are none to draw."""
	owed = frappe.utils.flt((unissued or {}).get("collectable"))
	if owed <= 0:
		return None

	drawn = carried.settle(owed)
	if drawn:
		carried.events.append(
			{"date": str(_opens_on(period_end)), "event": "Unissued invoices drawn", "amount": drawn}
		)
	return {"owed": owed, "from_credits": drawn, "shortfall": max(0.0, frappe.utils.flt(owed - drawn, 2))}


def _roll_findings(team, carried, settlement, unissued, drawn, calendar, today, mode) -> list:
	"""The findings of the month's charges: the month-end invoice (`settlement`, None without one) and,
	in the first month, the unissued drafts (`unissued`, drawn as `drawn`). None without a charge, or in
	a mode that does not derive. The amounts come from `_unpaid_charges`."""
	if mode != outcomes.DERIVED or not (settlement or drawn):
		return []
	amount, credits_due = _unpaid_charges(settlement, unissued, drawn)
	return outcomes.derive(team, amount, carried.currency, calendar["due_on"], today, credits_due=credits_due)


def _unpaid_charges(settlement, unissued, drawn) -> tuple[float, float | None]:
	"""The largest charge that the projected wallet leaves unpaid, and the total of the credits check.

	1. The largest charge is the invoice's shortfall, or the largest part of one draft that the wallet
	   leaves unpaid (`_largest_unpaid_draft`).
	2. The first month holds the credit balance to the invoice and its drafts, as `_project` does, but
	   to nothing once the projected wallet pays them all, for example after an injected top-up.
	3. A later month holds it to the invoice's own shortfall: None, so `derive` reads the amount."""
	invoice_short = settlement["shortfall"] if settlement else 0.0
	drafts_short = drawn["shortfall"] if drawn else 0.0
	amount = max(invoice_short, _largest_unpaid_draft(unissued, drawn))
	if unissued is None:
		return amount, None
	if invoice_short <= 0 and drafts_short <= 0:
		return amount, 0.0
	return amount, (settlement["owed"] if settlement else 0.0) + unissued["collectable"]


def _largest_unpaid_draft(unissued, drawn) -> float:
	"""The largest part of one draft (`get_unissued`) that the projected wallet leaves unpaid.

	The run opens the drafts in order and each draws what the drafts before it leave, so the credit
	`_draw_unissued` drew pays them in that order."""
	if not drawn:
		return 0.0
	credit, largest = drawn["from_credits"], 0.0
	for draft in unissued["drafts"]:
		paid = min(credit, draft["collectable"])
		credit -= paid
		largest = max(largest, draft["collectable"] - paid)
	return frappe.utils.flt(largest, 2)


def _suspend_if_unpaid(carried, settlement, drawn, verdict, calendar) -> None:
	"""Nothing recovered means the ladder runs, and the ladder ends in suspension. A draft that the
	projected wallet leaves unpaid runs it as the month-end invoice does."""
	shortfall = (settlement["shortfall"] if settlement else 0.0) + (drawn["shortfall"] if drawn else 0.0)
	if shortfall <= 0 or verdict.entailed_branch != "if_never_paid":
		return
	suspend = next((s for s in calendar["if_never_paid"] if s["stage"] == "Suspend"), None)
	if suspend:
		carried.suspend(suspend["date"])


def _settle(carried, invoice, period_start, calendar, mode, assume) -> dict | None:
	"""Draw the projected wallet down, then say what is left owing.

	Credits first, then whatever a card would have to cover — the same waterfall the
	real settlement follows. Only what credits actually cover is certain here; the card
	leg is exactly the part a projection must not claim to know.
	"""
	if not invoice:
		return None

	owed = frappe.utils.flt(invoice["expected_collection"])
	drawn = carried.settle(owed)
	shortfall = frappe.utils.flt(owed - drawn, 2)

	# An invoice the operator says is paid, or one credits covered outright, is money
	# in — and settled invoices are what move a team up the trust ladder.
	settled = shortfall <= 0 or (mode == outcomes.ASSUMED and assume == "pays_on_time")
	if settled:
		carried.record_paid(invoice["total"], period_start)

	return {
		"owed": owed,
		"from_credits": drawn,
		"shortfall": max(0.0, shortfall),
		"settled_by_credits": shortfall <= 0,
	}
