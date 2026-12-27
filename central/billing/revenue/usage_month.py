# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import json
from dataclasses import dataclass, field

import frappe
from frappe.query_builder import Order

from central.billing.revenue.usage_month_rows import (
	CONTEXT_FIELDS,
	CORRECTION,
	DOCTYPE,
	KEY_FIELDS,
	corrections_of,
	insert_missing,
	meter_filters,
	month_for,
	month_of,
	rated_rows,
	row_key,
	used_by_other_parts,
)
from central.billing.revenue.usage_reports import ESTIMATED

LEVEL = "Level"
# A state meter, such as addresses held, weighs its days like a level meter.
STATE = "State"
PEAKS = (LEVEL, STATE)
OPEN = "Open"
CREDIT_DUE = "Credit Due"
BILLED = "Billed"
CREDITED = "Credited"
NO_CHARGE = "No Charge"
WRITTEN_OFF = "Written Off"
BILLED_BY_HAND = "Billed By Hand"
# A correction in one of these states sets what its day bills: billed, credited, owed as a credit,
# rated as changing nothing, or billed by an operator. A written-off value was never billed, so it does not.
SETTLED = (BILLED, CREDITED, CREDIT_DUE, NO_CHARGE, BILLED_BY_HAND)
DAY_FIELDS = tuple(f"d{day:02d}" for day in range(1, 32))
WRITTEN = "written"
CORRECTED = "corrected"
MASKS = ("filled", "billed", "written_off", "waived", "estimated", "open_days", "unreported", "underived")
# For each mask that an invoice sets, the key of the day slot that names that invoice.
INVOICE_KEYS = {"billed": "invoice", "waived": "waived"}

READ_FIELDS = (
	*KEY_FIELDS,
	*CONTEXT_FIELDS,
	"name",
	"carries_bundle",
	"pruned",
	"slots",
	*MASKS,
	*DAY_FIELDS,
)


@dataclass
class Written:
	"""How many lines a write stored, the lines to send again, and the corrections it kept."""

	count: int = 0
	conflicts: list[dict] = field(default_factory=list)
	corrections: int = 0


def bit(day: int) -> int:
	"""The mask bit of a day of the month."""
	return 1 << (day - 1)


def write_lines(rows: list[dict], report: str | None, source: str) -> Written:
	"""Write merged day lines into their month rows, under one lock for the whole batch."""
	if not rows:
		return Written()
	now = frappe.utils.now_datetime()
	try:
		insert_missing(rows, now)
		months = _locked_months(rows)
	except frappe.QueryDeadlockError:
		# Another worker changed one of these rows after this transaction began. Under snapshot
		# isolation the lock is refused, so the whole batch is sent or read again.
		return Written(conflicts=list(rows))
	written = Written()
	for row in rows:
		month = month_for(months, row)
		if month is None:
			written.conflicts.append(row)
			continue
		outcome = month.apply(row, report, source, now)
		written.count += outcome == WRITTEN
		written.corrections += outcome == CORRECTED
	for rows_of_key in months.values():
		for month in rows_of_key:
			month.save(now)
	return written


def stamp_days(masks: dict[str, int], invoice: str, waived: dict[str, int] | None = None) -> None:
	"""Mark the counted days of these month rows as billed by the invoice, and the `waived` days as waived by it.

	A billed day keeps its invoice."""
	waived = waived or {}
	if not (masks or waived):
		return
	now = frappe.utils.now_datetime()
	table = frappe.qb.DocType(DOCTYPE)
	for month in _locked(table.name.isin(list(set(masks) | set(waived)))):
		name, billed = month.record["name"], month.record["billed"]
		month.stamp(masks.get(name, 0) & ~billed, invoice, now)
		month.waive(waived.get(name, 0) & ~billed, invoice, now)
		month.save(now)


def locked_meter_months(subscription: str, resource_type: str, dimension: str, month) -> "list[MonthRow]":
	"""A meter's month rows up to `month`, locked, so a draft bills the values it read."""
	table = frappe.qb.DocType(DOCTYPE)
	return _locked(
		(table.subscription == subscription)
		& (table.resource_type == resource_type)
		& (table.dimension == dimension)
		& (table.month <= month)
	)


def insert_month(meter, month, from_day: int = 1) -> None:
	"""Insert an empty row for a meter's month, to carry a month that has only late days, or a later part of it."""
	row = {
		name: meter.get(name) for name in (*CONTEXT_FIELDS, "service", "meter", "dimension", "subscription")
	}
	row = {**row, "subject": meter.day_subject, "day": month, "from_day": from_day}
	insert_missing([row], frappe.utils.now_datetime())


def carrier_of(meter, month, from_day: int = 1) -> frappe._dict:
	"""The locked row that carries a meter's rating for the part of a month from `from_day`: the one already rated, else the first by name."""
	part = rated_rows(meter, month, from_day)
	if not part:
		# Only late days of closed months, or the days after a cut: the part gets a row with no days of its own.
		insert_month(meter, month, from_day)
		part = rated_rows(meter, month, from_day)
	return next((row for row in part if row.counted_at), part[0])


def rated_part_and_used(meter, month, from_day: int) -> tuple[frappe._dict | None, float]:
	"""A rated part of the month, whose rate and monthly allowance every part shares (None before any part is rated), and how much of the allowance the billed parts other than the one from `from_day` used."""
	# A locking read sees a part that a draft billed after this transaction began.
	rated = [row for row in rated_rows(meter, month) if row.counted_at]
	return next(iter(rated), None), used_by_other_parts(rated, from_day)


def drop_unbilled_parts(meter, month, keep: int) -> None:
	"""Delete the unbilled later parts of a month other than the one from day `keep`.

	A part is left this way when the invoice cut before it is reissued, and must not bill its days twice.
	It loses no terms: the first part, from day 1, is never deleted, and it keeps the rate and monthly allowance
	that every part shares and that every correction updates."""
	frappe.db.delete(
		DOCTYPE,
		{
			**meter_filters(meter),
			"month": month,
			"from_day": ["not in", [1, keep]],
			"invoice": ["is", "not set"],
		},
	)


def release_days(invoice: str, team: str, since) -> None:
	"""Unmark the days a cancelled invoice billed. Only rows stamped since it was made can hold one."""
	now = frappe.utils.now_datetime()
	table = frappe.qb.DocType(DOCTYPE)
	for month in _locked((table.team == team) & (table.stamped_at >= since)):
		month.release(invoice)
		month.save(now)


class MonthRow:
	"""One locked Usage Month, changed in memory and saved with one statement."""

	def __init__(self, record: dict, corrections: list):
		self.record = record
		self.slots = slots_of(record.get("slots"))
		self.corrections = corrections
		self.changed_days: set[int] = set()
		self.is_changed = False
		self.stamped_at = None

	def has_day(self, day: int, mask: str = "filled") -> bool:
		return bool(frappe.utils.cint(self.record[mask]) & bit(day))

	def get_day(self, day: int) -> frappe._dict:
		"""The stored value of a day, shaped as a line."""
		slot = self.slots.get(str(day), {})
		return frappe._dict(
			quantity=frappe.utils.flt(self.record[DAY_FIELDS[day - 1]]),
			included=frappe.utils.flt(slot.get("included")),
			as_of=slot.get("as_of"),
			estimated=self.has_day(day, "estimated"),
			invoice=slot.get("invoice"),
			aggregation=self.record["aggregation"],
			report=slot.get("report"),
			segment=slot.get("segment"),
		)

	def get_open_days(self) -> list[frappe._dict]:
		"""The days not yet billed or written off, as the recount weighs them."""
		return [
			frappe._dict(
				month_row=self.record["name"],
				number=day,
				day=self.record["month"].replace(day=day),
				quantity=frappe.utils.flt(self.record[DAY_FIELDS[day - 1]]),
				included=frappe.utils.flt(self.slots.get(str(day), {}).get("included")),
				aggregation=self.record["aggregation"],
			)
			for day in days_of(frappe.utils.cint(self.record["open_days"]))
		]

	def apply(self, row: dict, report: str | None, source: str, now) -> str | None:
		"""Apply one line to its day: fill it, replace it, or keep a correction of a billed day."""
		if self.record["pruned"]:
			# Past retention the day values are gone, so a line has nothing to be weighed against.
			return None
		day = frappe.utils.getdate(row["day"]).day
		if not self.has_day(day):
			self._fill(day, row, report, source, now)
			return WRITTEN
		if self.has_day(day, "billed"):
			return self._correct(day, row, report)
		if not is_newer(self.get_day(day), row):
			return None
		self._replace(day, row, report, source, now)
		return WRITTEN

	def stamp(self, mask: int, invoice: str, now) -> None:
		"""Mark the days of `mask` as billed by the invoice."""
		self._mark(mask, "billed", invoice, now)

	def waive(self, mask: int, invoice: str, now) -> None:
		"""Mark the days of `mask` as waived by the invoice that applied the waiver."""
		self._mark(mask, "waived", invoice, now)

	def release(self, invoice: str) -> None:
		"""Unmark the days the invoice billed or waived."""
		for mask in INVOICE_KEYS:
			self._unmark(mask, invoice)

	def _mark(self, mask: int, field: str, invoice: str, now) -> None:
		"""Set the days of `mask` in the mask `field`, and name the invoice in their slots under the key of `field`."""
		if not mask:
			return
		for day in days_of(mask):
			self.slots[str(day)][INVOICE_KEYS[field]] = invoice
		self.record[field] = frappe.utils.cint(self.record[field]) | mask
		self.stamped_at = now
		self.is_changed = True

	def _unmark(self, field: str, invoice: str) -> None:
		key = INVOICE_KEYS[field]
		for day in days_of(frappe.utils.cint(self.record[field])):
			slot = self.slots.get(str(day), {})
			if slot.get(key) == invoice:
				del slot[key]
				self.record[field] &= ~bit(day)
				self.is_changed = True

	def save(self, now) -> None:
		if not self.is_changed:
			return
		table = frappe.qb.DocType(DOCTYPE)
		record = self.record
		record["open_days"] = (
			record["filled"] & ~record["billed"] & ~record["written_off"] & ~record["waived"]
		)
		record["unreported"] = record["billed"] & ~_answerable_days(self.slots)
		query = frappe.qb.update(table).set(table.slots, json.dumps(self.slots, sort_keys=True))
		for name in (*MASKS, "carries_bundle", *(DAY_FIELDS[day - 1] for day in self.changed_days)):
			query = query.set(table[name], record[name])
		if self.changed_days:
			query = query.set(table.changed_at, now)
		if self.stamped_at:
			query = query.set(table.stamped_at, self.stamped_at)
		query.set(table.modified, now).where(table.name == record["name"]).run()

	def _fill(self, day: int, row: dict, report: str | None, source: str, now) -> None:
		record = self.record
		record["filled"] |= bit(day)
		if row.get("estimated"):
			record["estimated"] |= bit(day)
		if row.get("written_off"):
			record["written_off"] |= bit(day)
		self.slots[str(day)] = {}
		self._set_value(day, row, report, source)
		self._set_reading(day, row, now)

	def _replace(self, day: int, row: dict, report: str | None, source: str, now) -> None:
		current = self.get_day(day)
		if current.aggregation in PEAKS:
			# An older reading may still raise the peak, but never brings back the bundle it was read with.
			raises = current.estimated or current.quantity < frappe.utils.flt(row["quantity"])
			as_new = current.estimated or _is_as_new(row, current)
		else:
			raises = as_new = True
		if raises:
			self._set_value(day, row, report, source)
		if as_new:
			self._set_reading(day, row, now)
		self.record["estimated"] &= ~bit(day)
		self.slots[str(day)]["landed_at"] = str(now)

	def _set_value(self, day: int, row: dict, report: str | None, source: str) -> None:
		slot = self.slots[str(day)]
		self.record[DAY_FIELDS[day - 1]] = frappe.utils.flt(row["quantity"])
		slot.update(source=ESTIMATED if row.get("estimated") else source, report=report)
		_set_optional(slot, "segment", row.get("segment"))
		_set_optional(slot, "amount", frappe.utils.flt(row.get("source_amount")))
		_set_optional(slot, "currency", row.get("source_currency"))
		# The derivation stays in the report body; the mask keeps the verdict made on receipt.
		if has_derivation(row):
			self.record["underived"] &= ~bit(day)
		else:
			self.record["underived"] |= bit(day)
		self.changed_days.add(day)
		self.is_changed = True

	def _set_reading(self, day: int, row: dict, now) -> None:
		"""When the day was read and landed, and the bundle read with it."""
		slot = self.slots[str(day)]
		# A line without a bundle keeps the stored one; absent is not 0.
		if "included" in row:
			_set_optional(slot, "included", frappe.utils.flt(row["included"]))
			if frappe.utils.flt(row["included"]) > 0:
				self.record["carries_bundle"] = 1
		_set_optional(slot, "as_of", str(row["as_of"]) if row.get("as_of") else None)
		slot["landed_at"] = str(now)
		self.changed_days.add(day)
		self.is_changed = True

	def _correct(self, day: int, row: dict, report: str | None) -> str | None:
		"""Keep a later value of a billed day as a correction. The billed value never changes."""
		current = self.get_day(day)
		last = self._last_value(day, current)
		if not is_newer(last, row) or frappe.utils.flt(row["quantity"]) == last.quantity:
			return None
		dropped = self._drop_open(day)
		settled = _settled_correction(self.corrections, day)
		billed = billed_value(self.corrections, day, current.quantity)
		if frappe.utils.flt(row["quantity"]) == billed:
			return CORRECTED if dropped else None
		self._add_correction(day, row, report, billed, settled or current, current.invoice)
		return CORRECTED

	def _last_value(self, day: int, current) -> frappe._dict:
		"""The day's latest value: its latest correction of any state, else its billed slot."""
		found = [c for c in self.corrections if c.day == day]
		if not found:
			return frappe._dict(current, invoice=None)
		latest = found[-1]
		return frappe._dict(current, invoice=None, quantity=latest.value, as_of=latest.as_of, estimated=False)

	def _drop_open(self, day: int) -> list:
		"""Remove the day's open correction, which a newer value replaces, and return what was removed."""
		found = [c for c in self.corrections if c.day == day and c.status == OPEN]
		for correction in found:
			frappe.db.delete(CORRECTION, {"name": correction.name})
			self.corrections.remove(correction)
		return found

	def _add_correction(self, day: int, row: dict, report, billed: float, origin, invoice) -> None:
		# The dispute window runs from the invoice that billed the day, whichever invoice bills the correction.
		billed_on = frappe.db.get_value("Invoice", invoice, "creation")
		correction = frappe.get_doc(
			{
				"doctype": CORRECTION,
				"parent": self.record["name"],
				"parenttype": DOCTYPE,
				"parentfield": "corrections",
				# Dropped open corrections leave gaps, so the next idx follows the highest, not the count.
				"idx": max((frappe.utils.cint(c.idx) for c in self.corrections), default=0) + 1,
				"day": day,
				"billed_value": billed,
				"value": frappe.utils.flt(row["quantity"]),
				# What set the value now billed, a report or a segment, and what replaces it.
				"original_report": origin.report,
				"report": report,
				"original_segment": origin.get("segment"),
				"segment": row.get("segment"),
				"as_of": row.get("as_of"),
				"derived": int(has_derivation(row)),
				"billed_invoice_date": frappe.utils.getdate(billed_on) if billed_on else None,
				# Higher or lower, the next draft rates it: only a value that lowers the bill is Credit Due.
				"status": OPEN,
			}
		)
		correction.db_insert()
		self.corrections.append(frappe._dict(correction.as_dict()))


def has_derivation(row: dict) -> bool:
	"""Whether a line came with how its value was worked out: evidence kept on receipt, or a segment."""
	# A pushed line's evidence is already the checked one: invalid evidence arrives here as None.
	return bool(row.get("evidence") or row.get("segment"))


def is_newer(current, row: dict) -> bool:
	"""Whether `row` should replace the stored day `current`."""
	if current.get("invoice") or row.get("estimated"):
		return False
	if current.get("estimated"):
		return True
	if current.get("aggregation") in PEAKS:
		is_higher = frappe.utils.flt(row["quantity"]) > frappe.utils.flt(current.get("quantity"))
		return is_higher or _is_rebundled(row, current)
	return frappe.utils.get_datetime(row["as_of"]) > frappe.utils.get_datetime(current.get("as_of"))


def _is_rebundled(row: dict, current) -> bool:
	"""Whether a reading no older than the day's last one says the plan's bundle changed, as a resize does."""
	if "included" not in row:
		return False
	if frappe.utils.flt(row["included"]) == frappe.utils.flt(current.get("included")):
		return False
	return _is_as_new(row, current)


def _is_as_new(row: dict, current) -> bool:
	"""Whether `row` was read no earlier than the stored day's last reading."""
	if not current.get("as_of"):
		return True
	return frappe.utils.get_datetime(row["as_of"]) >= frappe.utils.get_datetime(current.get("as_of"))


def _settled_correction(corrections: list, day: int):
	"""The latest correction of a day that set what the day bills, or None."""
	found = [c for c in corrections if c.day == day and c.status in SETTLED]
	return found[-1] if found else None


def billed_value(corrections: list, day: int, first: float) -> float:
	"""What a billed day bills now: its latest settled correction's value, else the value first billed."""
	settled = _settled_correction(corrections, day)
	return frappe.utils.flt(settled.value if settled else first)


def days_of(mask: int) -> list[int]:
	"""The days whose bit is set in `mask`."""
	return [day for day in range(1, 32) if mask & bit(day)]


def slots_of(value) -> dict:
	"""The slots of a month row, from its stored JSON."""
	if isinstance(value, dict):
		return value
	return json.loads(value) if value else {}


def _answerable_days(slots: dict) -> int:
	return sum(bit(int(day)) for day, slot in slots.items() if slot.get("report") or slot.get("segment"))


def _set_optional(slot: dict, key: str, value) -> None:
	"""Keep a slot small: an empty value is left out."""
	if value:
		slot[key] = value
	else:
		slot.pop(key, None)


def _locked_months(rows: list[dict]) -> dict[tuple, list[MonthRow]]:
	"""The month rows of these lines, by month key."""
	table = frappe.qb.DocType(DOCTYPE)
	found = _locked(
		table.service.isin(list({row["service"] for row in rows}))
		& table.subject.isin(list({row["subject"] for row in rows}))
		& table.month.isin(list({month_of(row["day"]) for row in rows}))
		# A later part of a month only carries a rating; its days stay on the month's own row.
		& (table.from_day == 1),
		with_corrections=True,
	)
	months: dict[tuple, list[MonthRow]] = {}
	for month in found:
		months.setdefault(row_key(month.record), []).append(month)
	return months


def _locked(condition, with_corrections: bool = False) -> list[MonthRow]:
	"""The month rows that match, locked in name order so two writers never deadlock."""
	table = frappe.qb.DocType(DOCTYPE)
	found = (
		frappe.qb.from_(table)
		.select(*(table[name] for name in READ_FIELDS))
		.where(condition)
		.orderby(table.name, order=Order.asc)
		.for_update()
	).run(as_dict=True)
	billed = [month.name for month in found if month.billed] if with_corrections else []
	corrections = corrections_of(billed)
	return [MonthRow(month, corrections.get(month.name, [])) for month in found]
