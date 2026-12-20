# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import add_months, flt, get_first_day, get_last_day, getdate
from pypika.terms import Criterion

from central.billing.catalog.commitments import BUNDLE
from central.billing.doctype.invoice.invoice import live_criterion
from central.billing.report._inventory import cost_per_vcpu, region_capacity
from central.billing.report._revenue import is_revenue
from central.billing.revenue.exchange_rates import to_inr
from central.billing.revenue.tax import internal_teams

VM_SERVICE = "VM Plans"


def billing_month(filters: dict) -> tuple:
	"""The month a report reads: `filters.month`, else the last closed month."""
	month = getdate(filters.get("month")) if filters.get("month") else add_months(getdate(), -1)
	return get_first_day(month), get_last_day(month)


def of_month(invoice, month) -> Criterion:
	"""Query condition on the Invoice table: the live invoices of the month that starts on `month`.

	Each invoice of a month starts in it: a cut on the 1st, and the month-end invoice on the day after the cut."""
	return live_criterion(invoice) & invoice.period_start.between(month, get_last_day(month))


class BilledMonth:
	"""Every invoice line billed for one month, with its revenue in INR and what it cost us.

	Revenue is the pre-tax line amount of an external team's invoice that was not waived. Cost is
	the server's vCPU share of its region's bare metal for a VM bundle, or the quantity times
	the Resource Type's cost per unit for anything metered. A server costs us on each day its plan was
	held, so each run of days that an incident waiver took off its plan adds a line that bills nothing
	and costs those days (`is_incident_waiver`)."""

	def __init__(self, filters: dict):
		self.start, self.end = billing_month(filters)
		self.filters = filters
		self.unit_costs = dict(
			frappe.get_all("Resource Type", fields=["name", "cost_per_unit_inr"], as_list=True)
		)
		self.capacity = region_capacity()
		self.lines = self._load()

	def _load(self) -> list:
		rows = self._billed_lines() + self._waived_days()
		days_in_month = (self.end - self.start).days + 1
		internal = internal_teams()
		for row in rows:
			row.service = row.category or (VM_SERVICE if row.resource_type == BUNDLE else row.resource_type)
			revenue = is_revenue(row.status, row.team, internal)
			row.revenue_inr = to_inr(row.amount, row.currency, self.start) if revenue else 0.0
			row.cost_inr = self._cost(row, days_in_month)
		return rows

	def _billed_lines(self) -> list:
		line = frappe.qb.DocType("Invoice Line Item")
		invoice = frappe.qb.DocType("Invoice")
		plan = frappe.qb.DocType("Plan")
		server = frappe.qb.DocType("Virtual Machine")
		query = (
			frappe.qb.from_(line)
			.join(invoice)
			.on(invoice.name == line.parent)
			.left_join(plan)
			.on(plan.name == line.plan)
			.left_join(server)
			.on(server.name == line.subscription_resource)
			.select(
				invoice.team,
				invoice.status,
				invoice.currency,
				line.plan,
				plan.category,
				line.resource_type,
				line.unit,
				line.quantity,
				line.amount,
				line.days,
				line.hours,
				line.subscription_resource.as_("server"),
				server.region,
				server.vcpus,
			)
			.where(line.parenttype == "Invoice")
		)
		return self._of_month_invoices(query, invoice).run(as_dict=True)

	def _waived_days(self) -> list:
		"""Each run of days that an incident waiver took off a server's plan, as a line of the server that bills nothing.

		The Invoice Waiver rows of a live invoice name the subscription, and its server gives the vCPUs and region."""
		waived = frappe.qb.DocType("Invoice Waiver")
		invoice = frappe.qb.DocType("Invoice")
		subscription = frappe.qb.DocType("Subscription")
		plan = frappe.qb.DocType("Plan")
		server = frappe.qb.DocType("Virtual Machine")
		query = (
			frappe.qb.from_(waived)
			.join(invoice)
			.on(invoice.name == waived.parent)
			.join(subscription)
			.on(subscription.name == waived.subscription)
			.join(server)
			.on(server.name == subscription.server_id)
			.left_join(plan)
			.on(plan.name == subscription.plan)
			.select(
				invoice.team,
				invoice.status,
				invoice.currency,
				subscription.plan,
				plan.category,
				waived.days,
				server.name.as_("server"),
				server.region,
				server.vcpus,
			)
			.where(waived.parenttype == "Invoice")
		)
		rows = self._of_month_invoices(query, invoice).run(as_dict=True)
		for row in rows:
			row.update(
				resource_type=BUNDLE, unit="day", quantity=0, amount=0.0, hours=0, is_incident_waiver=True
			)
		return rows

	def _of_month_invoices(self, query, invoice):
		"""`query` kept to the invoices of the month (`of_month`), and of the team the filters name."""
		query = query.where(of_month(invoice, self.start))
		if self.filters.get("team"):
			query = query.where(invoice.team == self.filters["team"])
		return query

	def _cost(self, row, days_in_month: int) -> float:
		if row.resource_type == BUNDLE:
			share = (flt(row.days) + flt(row.hours) / 24) / days_in_month
			return flt(row.vcpus) * cost_per_vcpu(self.capacity.get(row.region)) * share
		return flt(row.quantity) * flt(self.unit_costs.get(row.resource_type))
