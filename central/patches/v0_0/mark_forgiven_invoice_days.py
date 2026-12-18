import frappe

from central.billing.doctype.invoice.invoice import CANCELLED
from central.billing.revenue.usage_month_rows import DOCTYPE


def execute():
	"""Mark Days Forgiven on each cancelled invoice that a usage month still names, because its cancel kept its usage billed."""
	invoice = frappe.qb.DocType("Invoice")
	usage = frappe.qb.DocType(DOCTYPE)
	named = frappe.qb.from_(usage).select(usage.invoice).distinct().where(usage.invoice.isnotnull())
	(
		frappe.qb.update(invoice)
		.set(invoice.days_forgiven, 1)
		.where((invoice.status == CANCELLED) & invoice.name.isin(named))
	).run()
