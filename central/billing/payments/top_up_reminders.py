# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Top-up reminders for INR bills a saved card or UPI cannot pay (issue #191).

A card or UPI may pay off-session only up to the team's off-session limit. When the card
or UPI would be asked for more than that on the payment date, the team is asked to add
credit to its wallet 5 and 2 days before, and the billing page shows the same ask. The
card or UPI share follows the collector's draw: before the bill is issued it is what the
wallet leaves on the day the bill opens, or on the payment date for last month's bill that is
still not issued; after, the whole bill unless the wallet covers it. Unissued drafts open with
the bill and draw the wallet first, and each charge is held to the limit on its own. The ask
is the purchased credit that makes the wallet pay the drafts and the whole bill. Nothing here
moves money or changes the limit.
"""

import frappe
from frappe import _

from central.billing.doctype.billing_profile.billing_profile import DEFAULT_PAYMENT_DAY, get_payment_date
from central.billing.doctype.invoice.invoice import owed_filters
from central.billing.platform import notifications
from central.billing.platform.jobs import each_isolated
from central.billing.revenue import credits, tax
from central.billing.revenue.invoicing import wallet_draw

EVENT = "Top-up Reminder"
REMINDER_DAYS = (5, 2)
ROUND_TO = 100
PAGE_SIZE = 500
# An empty mode reads as Prepaid (collection_mode.status).
REMINDED_MODES = ("Prepaid", "Auto Charge", "", None)


def run_top_up_reminders() -> int:
	"""Daily: queue one job per page of teams whose payment date is 5 or 2 days away."""
	from central.billing.revenue.invoicing.run import billing_queue

	today = frappe.utils.getdate()
	teams = sorted(get_due_teams(today))
	pages = 0
	for start in range(0, len(teams), PAGE_SIZE):
		page = teams[start : start + PAGE_SIZE]
		frappe.enqueue(
			"central.billing.payments.top_up_reminders.remind_team_page",
			queue=billing_queue(),
			job_id=f"top-up-reminder::{today}::{page[-1]}",
			deduplicate=True,
			teams=page,
			today=str(today),
		)
		pages += 1
	return pages


def remind_team_page(teams: list[str], today: str) -> list[dict]:
	"""Remind one page of teams, so one bad team never stops the rest."""
	return each_isolated("Top-up reminder", "Billing Profile", teams, lambda team: remind_team(team, today))


def remind_team(team: str, today) -> dict:
	"""Send one team its reminder when its bill is due in 5 or 2 days and the wallet is short."""
	today = frappe.utils.getdate(today)
	due = get_top_up_due(team, today)
	if not due or frappe.utils.getdate(due["date"]) not in reminder_dates(today):
		return {"team": team, "skipped": "not_due"}
	if not is_first_notice_today(team, today):
		return {"team": team, "skipped": "already_reminded"}
	send_top_up_notice(team, due)
	return {"team": team, "reminded": True}


def get_top_up_due(team: str, today=None, forecast: dict | None = None) -> dict | None:
	"""What the team should add to its wallet before its next payment date, or None.

	`forecast` is this month's console forecast (`invoices.get_forecast`) when the caller already has it."""
	if not is_reminded_team(team):
		return None
	bill = get_next_bill(team, frappe.utils.getdate(today), forecast)
	return get_shortfall_due(team, bill.amount, bill.gst, bill.date, bill.invoice, bill.drafts, bill.opens_on)


def get_shortfall_due(
	team: str, bill: float, gst: float, date, invoice: str | None = None, drafts=(), opens_on=None
) -> dict | None:
	"""The top-up ask for `bill`, of which `gst` is GST, charged on `date`, after the unissued `drafts`
	(`engine.get_unissued`). The drafts and the bill open on `opens_on` and draw the wallet as it
	stands then. With `opens_on` None, for an issued bill or last month's bill not issued yet, the wallet is read on `date`.
	None when the wallet and the card or UPI pay each of them. A team with no saved method has a limit
	of 0.

	Each invoice is charged on its own, so the limit holds each charge and not their sum. The ask
	is the whole shortfall (`_top_up_ask`)."""
	from central.billing.payments import collection, collection_mode

	has_method = bool(collection.get_methods_left(team, invoice))
	limit = collection_mode.off_session_limit(team, invoice) if has_method else 0.0
	draws_on = opens_on or date
	shares = wallet_draw.get_charge_shares(team, "INR", drafts, draws_on, bill, gst)
	card_shares = [*shares.drafts, get_card_share(bill, shares.invoice, invoice)]
	if all(collection_mode.is_within_limit(limit, share) for share in card_shares):
		return None
	charges = wallet_draw.get_charges(drafts, bill, gst)
	return _top_up_ask(team, charges, draws_on, date, limit, has_method, invoice)


def _top_up_ask(
	team: str, charges: list[dict], draws_on, date, limit, has_method: bool, invoice
) -> dict | None:
	"""Purchased credit that makes the wallet pay each of `charges` (`collectable` and `gst` each), drawn
	in order as the wallet stands on `draws_on`, rounded up to ₹100. `date` is when the bill is charged.
	`amount_with_gst` is what that credit costs, and `tax_label` names its GST. `includes_earlier_gst`
	is set when part of its GST pays for earlier purchased credit that was bought without its GST,
	which makes the ask more than the gap."""
	lots, gst_left = wallet_draw.get_wallet_on(team, "INR", draws_on)
	rate = credits.top_up_gst_rate(team)
	credit = wallet_draw.TopUpAsk(lots, charges, gst_left, rate).credit(ROUND_TO)
	if credit is None:
		# No amount would be true to state, so nothing is asked.
		frappe.logger("billing").warning(f"top-up reminder skipped for {team}: no credit pays the bill")
		return None
	names = tax.get_tax_names(team)
	draws = wallet_draw.draw_in_order(lots, charges, gst_left)
	return {
		"amount": credit,
		"amount_with_gst": frappe.utils.flt(credit + credits.top_up_gst(team, credit), 2),
		"tax_label": names["tax_label"],
		"date": str(date),
		"limit": limit,
		"limit_tax_note": names["limit_tax_note"] if has_method else None,
		"has_method": has_method,
		"invoice": invoice,
		"includes_earlier_gst": any(draw.gst_unpaid > 0 for draw in draws)
		and wallet_draw.has_credit_without_gst(lots, gst_left, rate),
	}


def get_card_share(bill: float, owed: float, invoice: str | None = None) -> float:
	"""What the card or UPI is asked for on the payment date, when the wallet leaves `owed`.

	On the day a bill is issued the wallet pays what it can and the card the rest. Credit
	added after that pays the bill only when it covers all of it."""
	if frappe.utils.flt(owed, 2) <= 0:
		return 0.0
	return frappe.utils.flt(bill, 2) if invoice else frappe.utils.flt(owed, 2)


def send_top_up_notice(team: str, due: dict) -> dict:
	"""Email and in-app notice asking the team to add `due["amount"]` of credit to its wallet."""
	held = frappe.db.get_value("Billing Profile", team, "collection_mode") == "Action Required"
	return notifications.notify(
		team,
		EVENT,
		context={
			**format_due(due, held),
			"held": held,
			"topup": int(due["amount"]),
			"includes_earlier_gst": bool(due.get("includes_earlier_gst")),
		},
		reference_doctype="Invoice" if due.get("invoice") else None,
		reference_name=due.get("invoice"),
	)


def format_due(due: dict, held: bool = False) -> dict:
	"""The credit, its cost with GST and the GST it names, the payment date and the limit as
	the email and the billing page show them. The cost is left out when there is no GST on
	it. A held team's card or UPI is not charged, so its limit is not named. `limit_tax_note`
	is the tax the limited amounts include."""
	from central.billing.payments.payment_notices import format_date

	with_gst = frappe.utils.flt(due.get("amount_with_gst"))
	has_gst = with_gst > frappe.utils.flt(due["amount"])
	shows_limit = due["has_method"] and not held
	return {
		"amount": frappe.utils.fmt_money(due["amount"], currency="INR"),
		"amount_with_gst": frappe.utils.fmt_money(with_gst, currency="INR") if has_gst else None,
		"tax_label": (due.get("tax_label") or _("GST")) if has_gst else None,
		"payment_date": format_date(due["date"]),
		"limit": frappe.utils.fmt_money(due["limit"], currency="INR") if shows_limit else None,
		"limit_tax_note": due.get("limit_tax_note") if shows_limit else None,
	}


def is_reminded_team(team: str) -> bool:
	"""INR teams whose card or UPI pays after the wallet: Prepaid and Auto Charge."""
	profile = frappe.db.get_value("Billing Profile", team, ["currency", "collection_mode"], as_dict=True)
	return bool(profile) and profile.currency == "INR" and profile.collection_mode in REMINDED_MODES


def is_first_notice_today(team: str, today) -> bool:
	"""Whether the team has had no top-up notice today. The profile row lock makes two
	runs wait for each other. The log is read with a locking read, which sees a notice
	the other run committed after this transaction began."""
	profile = frappe.qb.DocType("Billing Profile")
	frappe.qb.from_(profile).select(profile.name).where(profile.name == team).for_update().run()
	log = frappe.qb.DocType("Billing Notification Log")
	sent = (
		frappe.qb.from_(log)
		.select(log.name)
		.where((log.team == team) & (log.event_type == EVENT) & (log.creation >= frappe.utils.getdate(today)))
		.limit(1)
		.for_update()
		.run()
	)
	return not sent


def reminder_dates(today) -> list:
	return [frappe.utils.getdate(frappe.utils.add_days(today, days)) for days in REMINDER_DAYS]


def get_next_bill(team: str, today, forecast: dict | None = None) -> frappe._dict:
	"""The next bill (`amount`, of which `gst` is GST), its payment `date`, its `invoice` once
	issued, and the unissued `drafts` that draw the wallet before it (`engine.get_unissued`). The bill
	and its drafts open on `opens_on`, when the collector draws the wallet for them. With `opens_on`
	None the wallet is read on the payment date.

	1. An issued invoice not yet charged is that bill, read on its payment date.
	2. Up to this month's payment date, last month's bill not issued yet: its month-end draft, or
	   its projection when there is none, read on the payment date. A held draft opens when its hold
	   clears, which can be after promotional credit expires, and the payment date never asks too
	   little for a bill charged then. Its drafts draw first on the same day.
	3. Otherwise this month's forecast, paid on the payment date next month. It and its drafts
	   open on the 1st, when the month closes.

	Only one step gives the bill, so no draft is counted twice."""
	invoice = _get_uncharged_invoice(team, today)
	if invoice:
		return _issued_bill(invoice)
	month_start = frappe.utils.get_first_day(today)
	pay_on = get_payment_date(team, month_start)
	if today <= pay_on and (last_bill := _get_unissued_last_bill(team, today)) is not None:
		return frappe._dict(last_bill, date=pay_on, invoice=None, opens_on=None)
	if forecast:
		bill = _projected_bill(team, forecast["projected_total"], forecast["unissued_drafts"])
	else:
		bill = get_forecast_bill(team, month_start, today)
	next_month = frappe.utils.add_months(month_start, 1)
	return frappe._dict(bill, date=get_payment_date(team, next_month), invoice=None, opens_on=next_month)


def get_forecast_bill(team: str, period_start, today) -> dict:
	"""The projected bill of the month from `period_start` with the drafts the run opens before
	it (`_projected_bill`): the figures the dashboard forecast shows."""
	from central.billing.projection import engine

	# Unguarded like the dashboard forecast: a job may hold the reminder's own writes.
	projection = engine.project(
		team,
		period_start,
		frappe.utils.get_last_day(period_start),
		today=today,
		mode="Optimistic",
		guarded=False,
	)
	total = (projection["invoice"] or {}).get("total")
	return _projected_bill(team, total, projection["unissued"]["drafts"])


def get_due_teams(today) -> set[str]:
	"""Teams that may owe a reminder today, read without a forecast: an INR team on a
	reminded mode whose payment day is 5 or 2 days away, or whose issued bill is charged then."""
	dates = reminder_dates(today)
	return _teams_by_payment_day(dates) | _teams_by_invoice(dates)


def _teams_by_payment_day(dates: list) -> set[str]:
	days = {date.day for date in dates}
	# A profile with no payment day is charged on the default day.
	if DEFAULT_PAYMENT_DAY in days:
		days.add(0)
	profiles = frappe.get_all(
		"Billing Profile",
		filters={"currency": "INR", "payment_day": ["in", list(days)]},
		fields=["team", "collection_mode"],
	)
	return {row.team for row in profiles if row.collection_mode in REMINDED_MODES}


def _teams_by_invoice(dates: list) -> set[str]:
	return set(
		frappe.get_all(
			"Invoice",
			filters=[
				*owed_filters(),
				["invoice_type", "=", "Billable"],
				["currency", "=", "INR"],
				["expected_collection", ">", 0],
				["payment_date", "in", dates],
			],
			pluck="team",
			distinct=True,
		)
	)


def _get_unissued_last_bill(team: str, today) -> dict | None:
	"""Last month's bill while it is not issued, or None once it is issued or it is not billed.

	1. No month-end invoice is drafted yet: the projection of the month (`get_forecast_bill`).
	2. A month-end draft that is not Billable, or that is issued: None.
	3. Otherwise the month-end draft, after every unissued draft that ends before it, such as a
	   reissued cut."""
	from central.billing.projection import engine

	start = frappe.utils.getdate(frappe.utils.add_months(frappe.utils.get_first_day(today), -1))
	end = frappe.utils.get_last_day(start)
	month_end = frappe.db.get_value(
		"Invoice",
		{"team": team, "period_end": end, "status": ["!=", "Cancelled"]},
		["invoice_type", "due_date", "expected_collection", "output_tax_amount"],
		as_dict=True,
	)
	if not month_end:
		return get_forecast_bill(team, start, today)
	if month_end.invoice_type != "Billable" or month_end.due_date:
		return None
	return {
		"amount": frappe.utils.flt(month_end.expected_collection),
		"gst": frappe.utils.flt(month_end.output_tax_amount),
		"drafts": engine.get_unissued(team, frappe.utils.add_days(end, -1))["drafts"],
	}


def _projected_bill(team: str, total, drafts: list[dict]) -> dict:
	"""A projected bill, tax included, with the unissued `drafts` the run opens before it. Its GST
	is read at the team's rate today."""
	total = frappe.utils.flt(total)
	rate = credits.top_up_gst_rate(team)
	return {"amount": total, "gst": total - total / (1 + rate), "drafts": drafts}


def _issued_bill(invoice) -> frappe._dict:
	due = frappe.utils.flt(invoice.expected_collection)
	return frappe._dict(
		amount=due,
		gst=wallet_draw.gst_still_due(invoice, due),
		date=invoice.payment_date,
		invoice=invoice.name,
		drafts=(),
		opens_on=None,
	)


def _get_uncharged_invoice(team: str, today):
	"""The team's issued invoice whose payment date has not passed, earliest first."""
	rows = frappe.get_all(
		"Invoice",
		filters=[
			*owed_filters(),
			["team", "=", team],
			["invoice_type", "=", "Billable"],
			["expected_collection", ">", 0],
			["payment_date", ">=", today],
		],
		fields=["name", "expected_collection", "payment_date", "total", "tds_amount", "output_tax_amount"],
		order_by="payment_date asc",
		limit=1,
	)
	return rows[0] if rows else None
