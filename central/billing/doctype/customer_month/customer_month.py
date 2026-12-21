# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, add_months, flt, get_datetime, get_first_day, getdate, now_datetime

from central.billing.doctype.billing_month_snapshot.billing_month_snapshot import (
	FREEZE_DAY,
	set_mrr_from_customer_months,
)
from central.billing.platform.jobs import each_isolated
from central.billing.report._customer_growth import (
	MonthMovement,
	customer_size,
	first_paid_months,
	size_limits,
	team_money,
)
from central.billing.revenue.tax import internal_teams
from central.billing.settings import growth_levels

DOCTYPE = "Customer Month"


class CustomerMonth(Document):
	def autoname(self):
		self.name = f"{self.team}-{getdate(self.month).strftime('%Y-%m')}"

	def before_save(self):
		self.is_counted_in_growth = (
			max(flt(self.mrr), flt(self.mrr_last_month)) >= growth_levels()["growth_minimum_mrr"]
		)
		self.profit = flt(self.billed) - flt(self.cost)


def on_doctype_update():
	frappe.db.add_unique(DOCTYPE, ["team", "month"], constraint_name="unique_team_month")
	frappe.db.add_index(DOCTYPE, ["month"])


def record_customer_months() -> None:
	"""Daily job: record this month's MRR movement, then last month's money and MRR until they freeze."""
	this_month = get_first_day(getdate())
	work = {this_month: record_month_state, add_months(this_month, -1): record_closed_month}
	each_isolated(DOCTYPE, DOCTYPE, list(work), lambda month: work[month](month))


def record_month_state(month, at=None) -> None:
	"""Write each team's MRR movement in `month`. `at` is the end of a closed month; without it, the end is now."""
	moved = MonthMovement(month, at)
	internal = internal_teams()
	teams = moved.teams(internal)
	limits = size_limits(moved.after, internal)
	# A team written earlier in the month whose MRR is gone at both ends goes back to none.
	earlier = frappe.get_all(DOCTYPE, filters={"month": moved.start, "movement": ["is", "set"]}, pluck="team")
	cohorts = first_paid_months(teams | set(earlier))
	for team in teams | set(earlier):
		state = moved.state(team)
		size = customer_size(state["run_rate"] or state["run_rate_last_month"], limits)
		_save(_row(team, moved.start), {**state, "segment": size, "first_paid_month": cohorts.get(team)})


def record_closed_month(month) -> None:
	"""Rewrite a closed `month`: each team's MRR movement and payer state, then what it was billed and paid.
	All of it freezes on the 10th of the next month."""
	start = get_first_day(month)
	if frappe.db.exists(DOCTYPE, {"month": start, "month_closed_on": ["is", "set"]}):
		return

	# The month-end invoice is made after the month ends and is paid later, so its payer states change until the freeze.
	record_closed_month_mrr(start)

	values = {"has_month_figures": 1}
	if getdate() >= add_days(add_months(start, 1), FREEZE_DAY - 1):
		values["month_closed_on"] = getdate()
	money = {team: row for team, row in team_money(start, internal_teams()).items() if any(row.values())}
	cohorts = first_paid_months(set(money))
	for team, row in money.items():
		_save(_row(team, start), {**row, **values, "first_paid_month": cohorts.get(team)})


def record_closed_month_mrr(month) -> None:
	"""Write each team's MRR movement to the end of a closed `month`, then the month's MRR from those rows."""
	record_month_state(month, at=get_datetime(add_months(month, 1)))
	set_mrr_from_customer_months(month)


def _row(team: str, month) -> Document:
	name = f"{team}-{getdate(month).strftime('%Y-%m')}"
	if frappe.db.exists(DOCTYPE, name):
		return frappe.get_doc(DOCTYPE, name)
	return frappe.new_doc(DOCTYPE, team=team, month=month)


def _save(row: Document, values: dict) -> None:
	row.update({**values, "recorded_at": now_datetime()})
	# Only this job writes a row: no role can create or edit one.
	row.save(ignore_permissions=True)
