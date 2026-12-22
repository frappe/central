# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import html
from datetime import datetime, time, timedelta
from typing import NamedTuple

import frappe
from frappe.query_builder.functions import Coalesce

# The resource type of a plan line: a server or a service plan, billed by the day or the hour.
PLAN_LINE = "bundle"


class Row(NamedTuple):
	"""One row an invoice prints: the lines of one Item for one server or service. Its text is HTML.

	`pdf_description` is the text the PDF prints. `sales_invoice_description` is the same text
	without the amount of each line, because promotional credit reprices the Sales Invoice row."""

	item_code: str
	document_name: str
	plan: str
	pdf_description: str
	sales_invoice_description: str
	amount: float


class LineItems:
	"""The accounting Item of each line of one invoice, and the rows the invoice prints.

	1. A plan line takes the Item of its Plan's category.
	2. A plan line with no Plan (a composed config) takes the category of its subscription:
	   the category of its sub-category, else of the Plan it has now.
	3. A usage line takes the Item of its Resource Type.
	4. A line with no Item set takes the service item of Billing Settings.

	All lookups for an invoice are a fixed number of queries."""

	def __init__(self, team: str, lines: list, default_item: str):
		self.lines = lines
		self.default_item = default_item
		resources = {line.subscription_resource for line in lines if line.subscription_resource}
		self.plans = _by_name("Plan", {line.plan for line in lines if line.plan}, ["title", "category"])
		self.servers = _by_name("Virtual Machine", resources, ["title"])
		subscriptions = _team_subscriptions(team, resources)
		self.composed = _categories(subscriptions)
		self.service_subjects = _service_subjects(subscriptions)
		categories = {plan.category for plan in self.plans.values()} | set(self.composed.values())
		self.category_items = _items("Plan Category", categories)
		self.resource_items = _items("Resource Type", {line.resource_type for line in lines} - {PLAN_LINE})

	def get_rows(self, currency: str) -> list[Row]:
		"""The invoice as printed rows: one per Item of each server or service, in the order of
		each row's first line.

		A row's description names the Item and the server or service, then each line of it on its
		own line: a plan and its dates. When the row has more than one line, the PDF also shows the
		amount of each line."""
		groups: dict[tuple[str, str], list] = {}
		for line in self.lines:
			key = (self._get_mapped_item(line) or self.default_item, line.subscription_resource or "")
			groups.setdefault(key, []).append(line)
		return [self._row(item, group, currency) for (item, _), group in groups.items()]

	def _row(self, item: str, group: list, currency: str) -> Row:
		first = group[0]
		title = _joined((item, self._resource_title(first)), " · ")
		details = [self._detail(line) for line in group]
		return Row(
			item_code=item,
			document_name=_escaped(
				first.subscription_resource or first.project_title or first.resource_type or ""
			),
			# The plan the row holds at the end of the period. A usage line after it has no plan.
			plan=_escaped(next((line.plan for line in reversed(group) if line.plan), "")),
			pdf_description=_html_lines(title, _with_amounts(details, group, currency)),
			sales_invoice_description=_html_lines(title, details),
			amount=frappe.utils.flt(sum(frappe.utils.flt(line.amount) for line in group), 2),
		)

	def _resource_title(self, line) -> str | None:
		"""A service shows its project title, if any, not its ID. Any other resource is a server:
		its title, else its ID, also when its Virtual Machine record is gone."""
		resource = line.subscription_resource
		if not resource or resource in self.service_subjects:
			return line.project_title
		server = self.servers.get(resource)
		return (server.title if server else None) or resource

	def _detail(self, line) -> str:
		return _joined([self._service(line), _quantity(line), line.description, _period(line)], " · ")

	def _service(self, line) -> str | None:
		"""What a line bills: its plan, else its resource type, such as "Storage". A resource type
		that its unit repeats, such as "Tokens" for "1,200,000 tokens", is left out."""
		if plan := self.plans.get(line.plan):
			return plan.title
		if line.plan:
			return line.plan
		if line.resource_type == PLAN_LINE or _is_unit(line.resource_type, line.unit):
			return None
		return line.resource_type

	def _get_mapped_item(self, line) -> str | None:
		if plan := self.plans.get(line.plan):
			return self.category_items.get(plan.category)
		if line.resource_type == PLAN_LINE:
			return self.category_items.get(self.composed.get(line.subscription_resource))
		return self.resource_items.get(line.resource_type)


def mapped_items() -> list[tuple[str, str]]:
	"""Each service that has its own Item, as (service, Item), for the accounting setup check."""
	return [
		(f"{doctype} {row.name}", row.accounting_item)
		for doctype in ("Plan Category", "Resource Type")
		for row in frappe.get_all(
			doctype, filters={"accounting_item": ["is", "set"]}, fields=["name", "accounting_item"]
		)
	]


def split_by_item(items: list[dict], amount: float) -> list[tuple[str, float]]:
	"""Share `amount` over the Items of a Sales Invoice by their amounts, one share per Item.

	An Item whose rows add up to nothing or less gets no share. The last share takes the
	rounding remainder, so the shares add up to `amount` exactly."""
	weights: dict[str, float] = {}
	for row in items:
		weights[row["item_code"]] = weights.get(row["item_code"], 0) + frappe.utils.flt(row.get("amount"))
	weights = {item: weight for item, weight in weights.items() if weight > 0}
	whole = sum(weights.values())
	if not whole:
		return [(items[0]["item_code"], frappe.utils.flt(amount, 2))]
	shares = [(item, frappe.utils.flt(amount * weight / whole, 2)) for item, weight in weights.items()]
	last_item = shares[-1][0]
	shares[-1] = (last_item, frappe.utils.flt(amount - sum(share for _, share in shares[:-1]), 2))
	return shares


def _by_name(doctype: str, names: set, fields: list[str]) -> dict:
	if not names:
		return {}
	rows = frappe.get_all(doctype, filters={"name": ["in", list(names)]}, fields=["name", *fields])
	return {row.name: row for row in rows}


def _items(doctype: str, names: set) -> dict[str, str]:
	return {name: row.accounting_item for name, row in _by_name(doctype, names, ["accounting_item"]).items()}


def _team_subscriptions(team: str, resources: set) -> list[dict]:
	"""The team's subscriptions of `resources`: the server or service subject of each, and its
	category, from its sub-category, else from its Plan. A line with no Plan reads that category."""
	if not resources:
		return []
	subscription = frappe.qb.DocType("Subscription")
	sub_category = frappe.qb.DocType("Plan Sub-Category")
	plan = frappe.qb.DocType("Plan")
	resource = subscription.server_id.isin(list(resources)) | subscription.service_subject.isin(
		list(resources)
	)
	return (
		frappe.qb.from_(subscription)
		.left_join(sub_category)
		.on(sub_category.name == subscription.sub_category)
		.left_join(plan)
		.on(plan.name == subscription.plan)
		.select(
			subscription.server_id,
			subscription.service_subject,
			Coalesce(sub_category.category, plan.category).as_("category"),
		)
		.where(subscription.team == team)
		.where(resource)
		.run(as_dict=True)
	)


def _categories(subscriptions: list[dict]) -> dict[str, str]:
	"""The category of each server or service, by its resource."""
	return {row.server_id or row.service_subject: row.category for row in subscriptions if row.category}


def _service_subjects(subscriptions: list[dict]) -> set[str]:
	"""The resources that are services, so a row knows a service from a server."""
	return {row.service_subject for row in subscriptions if row.service_subject}


def _escaped(text: str) -> str:
	"""`text` as HTML, for customer-set text such as a server title. Quotes stay as they are: the
	accounting system sanitizes the snapshot JSON, which turns `&quot;` back into a quote."""
	return html.escape(text, quote=False)


def _is_unit(resource_type: str | None, unit: str | None) -> bool:
	return frappe.utils.cstr(resource_type).lower() == frappe.utils.cstr(unit).lower()


def _with_amounts(details: list[str], group: list, currency: str) -> list[str]:
	"""Each line's detail and its amount. A row of one line shows its amount as the row's rate."""
	if len(group) == 1:
		return details
	return [
		_joined((detail, frappe.utils.fmt_money(line.amount, currency=currency)), " · ")
		for detail, line in zip(details, group, strict=True)
	]


def _html_lines(title: str, details: list[str]) -> str:
	return _joined((_escaped(part) for part in (title, *details)), "<br>")


def _joined(parts, separator: str) -> str:
	return separator.join(part for part in parts if part)


def _quantity(line) -> str | None:
	"""How much a usage line bills, such as "1,200,000 tokens". A plan line says it by its period."""
	if line.resource_type == PLAN_LINE or not line.unit:
		return None
	# Two decimals are enough, but a small billed quantity must not print as 0.
	value = frappe.utils.flt(line.quantity, 2) or frappe.utils.flt(line.quantity, 6)
	return f"{value:,.10g} {line.unit}"


def _period(line) -> str | None:
	"""The dates a line bills, the last one included: "1 Dec 2026 to 31 Dec 2026"."""
	if not line.period_from:
		return frappe.utils.formatdate(line.charge_date, "d MMM yyyy") if line.charge_date else None
	start = frappe.utils.get_datetime(line.period_from)
	end = frappe.utils.get_datetime(line.period_to or line.period_from)
	# A period ends at midnight of the day after it, so its last day is the day before.
	last_day = end - timedelta(days=1) if end.time() == time.min and end > start else end
	if last_day.date() == start.date():
		return _day(start)
	return f"{_day(start)} to {_day(last_day)}"


def _day(moment: datetime) -> str:
	return frappe.utils.formatdate(moment.date(), "d MMM yyyy")
