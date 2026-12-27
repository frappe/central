import frappe


def execute():
	"""Keep the monthly allowance on each rated month. Every month so far has one part, so it is the allowance it was rated with."""
	table = frappe.qb.DocType("Usage Month")
	(
		frappe.qb.update(table)
		.set(table.month_allowance, table.locked_allowance)
		.where(table.counted_at.isnotnull())
	).run()
