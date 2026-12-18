import frappe

from central.billing.doctype.invoice.invoice import CANCELLED
from central.billing.revenue.usage_month_rows import DOCTYPE


def execute():
	"""Mark Days Forgiven on each cancelled invoice that a usage month still names, because its cancel kept its usage billed."""
	names = _forgiven_invoices()
	if not names:
		return
	invoice = frappe.qb.DocType("Invoice")
	# Update by name: MariaDB can refuse an update whose subquery reads the same table.
	frappe.qb.update(invoice).set(invoice.days_forgiven, 1).where(invoice.name.isin(names)).run()


def _forgiven_invoices() -> list[str]:
	"""The cancelled invoices that a usage month names and that no live invoice of the team overlaps.

	A live invoice that overlaps the cancelled one bills its days. A mark there would stop the next run or reissue of that period."""
	invoice = frappe.qb.DocType("Invoice")
	live = frappe.qb.DocType("Invoice").as_("live")
	usage = frappe.qb.DocType(DOCTYPE)
	named = frappe.qb.from_(usage).select(usage.invoice).distinct().where(usage.invoice.isnotnull())
	return (
		frappe.qb.from_(invoice)
		.left_join(live)
		.on(
			(live.team == invoice.team)
			& (live.status != CANCELLED)
			& (live.period_start <= invoice.period_end)
			& (live.period_end >= invoice.period_start)
		)
		.select(invoice.name)
		.distinct()
		.where((invoice.status == CANCELLED) & invoice.name.isin(named))
		.where(live.name.isnull())
	).run(pluck=True)
