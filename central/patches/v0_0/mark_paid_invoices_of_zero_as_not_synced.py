import frappe


def execute() -> None:
	"""A paid invoice with a total of 0 sells nothing, so it is never sent to the accounting system.

	`Invoice.set_sync_not_required` marks such an invoice when it is saved. This also marks one whose sync failed."""
	invoice = frappe.qb.DocType("Invoice")
	frappe.qb.update(invoice).set(invoice.erpnext_sync_status, "Not Required").where(
		(invoice.status == "Paid")
		& (invoice.total == 0)
		& invoice.erpnext_sync_status.isin(["Pending", "Failed"])
	).run()
