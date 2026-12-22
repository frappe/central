import frappe
from pypika.terms import ExistsCriterion

from central.billing.doctype.invoice.invoice import CANCELLED
from central.billing.revenue.usage_month_rows import DOCTYPE


def execute():
	"""Mark Days Forgiven on each cancelled invoice that a usage month still names, unless a live invoice of the team overlaps it.

	1. A usage month still names a cancelled invoice when its cancel kept its usage billed.
	2. A live invoice that overlaps the cancelled one bills its days. A mark there would stop the next run or reissue of that period."""
	invoice = frappe.qb.DocType("Invoice")
	live = frappe.qb.DocType("Invoice").as_("live")
	usage = frappe.qb.DocType(DOCTYPE)
	named = frappe.qb.from_(usage).select(usage.invoice).where(usage.invoice.isnotnull())
	overlapping_live = (
		frappe.qb.from_(live)
		.select(live.name)
		.where(live.team == invoice.team)
		.where(live.status != CANCELLED)
		.where(live.period_start <= invoice.period_end)
		.where(live.period_end >= invoice.period_start)
	)
	frappe.qb.update(invoice).set(invoice.days_forgiven, 1).where(
		(invoice.status == CANCELLED) & invoice.name.isin(named) & ExistsCriterion(overlapping_live).negate()
	).run()
