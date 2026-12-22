# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Usage Month rows by their key: insert the missing ones, find a line's row, and read corrections."""

import datetime
from typing import TYPE_CHECKING

import frappe
from frappe import _

if TYPE_CHECKING:
	from central.billing.revenue.usage_month import MonthRow

DOCTYPE = "Usage Month"
CORRECTION = "Usage Month Correction"
META_FIELDS = ("name", "creation", "modified", "owner", "modified_by")
KEY_FIELDS = ("service", "subject", "meter", "dimension", "month", "subscription")
CONTEXT_FIELDS = ("aggregation", "team", "resource_type", "unit")


def month_of(on) -> datetime.date:
	"""The first day of the month of `on`."""
	return frappe.utils.getdate(on).replace(day=1)


def row_key(row) -> tuple:
	"""The month key of a line or a month row, without its subscription."""
	return (
		row["service"],
		row["subject"],
		row["meter"],
		row.get("dimension") or "",
		month_of(row.get("day") or row.get("month")),
	)


def month_for(months: dict, row: dict) -> "MonthRow | None":
	"""The row that holds the line's day, else the row of the line's subscription."""
	candidates = months.get(row_key(row), [])
	day = frappe.utils.getdate(row["day"]).day
	for month in candidates:
		if month.has_day(day):
			return month
	# A row inserted by a worker that committed after this transaction began is not seen.
	# `months` holds only the part from day 1 (`_locked_months`), so a later part of a month never takes a day.
	return next((month for month in candidates if month.record["subscription"] == row["subscription"]), None)


def insert_missing(rows: list[dict], now) -> None:
	"""Insert an empty month row for each line's month, subscription and part that has none."""
	user = frappe.session.user
	keys = {(*row_key(row), row["subscription"], row.get("from_day") or 1): row for row in rows}
	values = [
		(
			frappe.generate_hash(length=12),
			now,
			now,
			user,
			user,
			*key,
			*(row.get(name) for name in CONTEXT_FIELDS),
		)
		for key, row in keys.items()
	]
	frappe.db.bulk_insert(
		DOCTYPE,
		[*META_FIELDS, *KEY_FIELDS, "from_day", *CONTEXT_FIELDS],
		values,
		ignore_duplicates=True,
	)


def meter_filters(meter) -> dict:
	"""The filters that select one meter's month rows."""
	return {key: meter[key] for key in ("subscription", "resource_type", "dimension")}


def rated_rows(meter, month, from_day: int | None = None) -> list[frappe._dict]:
	"""A meter's month rows of `month`, only the part from `from_day` when it is given, locked in name order, with how they were rated."""
	filters = {**meter_filters(meter), "month": month}
	if from_day:
		filters["from_day"] = from_day
	return frappe.qb.get_query(
		DOCTYPE,
		filters=filters,
		fields=[
			"name",
			"from_day",
			"counted_at",
			"invoice",
			"rate_date",
			"terms_corrected",
			"quantity",
			"billed_quantity",
			"month_allowance",
			"locked_rate",
			"locked_allowance",
		],
		order_by="name asc",
		for_update=True,
	).run(as_dict=True)


def used_by_other_parts(rows: list[frappe._dict], from_day: int) -> float:
	"""How much of the monthly allowance the month's billed parts other than the one from `from_day` used."""
	return sum(
		max(0.0, frappe.utils.flt(row.quantity) - frappe.utils.flt(row.billed_quantity))
		for row in rows
		if row.counted_at and row.invoice and row.from_day != from_day
	)


def get_month_allowance(parts: list[frappe._dict]) -> float:
	"""The allowance of a usage month across the parts a cut made of it.

	1. An operator's correction marks every rated part of the month, so its allowance wins, zero included.
	2. A daily bundle gives each part the bundle of its own days, so those add up.
	3. Otherwise the parts share the plan's monthly allowance, so it counts once."""
	corrected = [frappe.utils.flt(part.month_allowance) for part in parts if part.terms_corrected]
	if corrected:
		return max(corrected)
	if any(part.carries_bundle for part in parts):
		return sum(frappe.utils.flt(part.locked_allowance) for part in parts)
	return max(_shared_allowance(part) for part in parts)


def _shared_allowance(part: frappe._dict) -> float:
	"""The plan's monthly allowance that a part kept, or its own allowance when it kept none."""
	return frappe.utils.flt(part.month_allowance) or frappe.utils.flt(part.locked_allowance)


def locked_month(name: str) -> tuple[frappe._dict, list[frappe._dict]]:
	"""Row `name` and every part of its month, locked in name order as a recount locks them, so the two cannot deadlock.

	Row `name` comes from the locking read, so it holds the terms that committed last."""
	key = frappe.db.get_value(
		DOCTYPE, name, ["subscription", "resource_type", "dimension", "month"], as_dict=True
	)
	parts = rated_rows(key, key.month)
	row = next((part for part in parts if part.name == name), None)
	if not row:
		# A reissue can delete an unbilled later part after this request read its key.
		frappe.throw(_("Usage Month {0} does not exist.").format(name), frappe.DoesNotExistError)
	return row, parts


def set_month_terms(
	parts: list[frappe._dict], from_day: int, rate: float | None = None, allowance: float | None = None
) -> float | None:
	"""Give every rated part of a month this rate and monthly allowance, so its later parts and reissues use them.

	`parts` are the rows of the month that `locked_month` locked.
	A corrected allowance marks every rated part, so a recount gives each part the allowance and not its daily bundle.
	Return what is left of the allowance for the part from `from_day`: the allowance less what the other billed parts
	used, never below zero. None when no allowance is given."""
	rated = [part.name for part in parts if part.counted_at]
	terms = {"locked_rate": rate, "month_allowance": allowance}
	values = {field: frappe.utils.flt(value) for field, value in terms.items() if value is not None}
	if allowance is not None:
		values["terms_corrected"] = 1
	if rated:
		frappe.db.set_value(DOCTYPE, {"name": ["in", rated]}, values, update_modified=False)
	if allowance is None:
		return None
	return max(0.0, frappe.utils.flt(allowance) - used_by_other_parts(parts, from_day))


def corrections_of(names: list[str]) -> dict[str, list]:
	"""The corrections of these month rows by row, in the order they were made."""
	if not names:
		return {}
	rows = frappe.get_all(
		CORRECTION,
		filters={"parent": ["in", names], "parenttype": DOCTYPE},
		fields=["name", "parent", "idx", "day", "value", "as_of", "status", "report", "segment", "invoice"],
		order_by="idx asc, creation asc",
	)
	by_parent: dict[str, list] = {}
	for row in rows:
		by_parent.setdefault(row.parent, []).append(row)
	return by_parent
