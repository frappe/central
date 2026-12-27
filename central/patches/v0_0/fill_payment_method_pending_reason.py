import frappe


def execute():
	"""Fill the pending reason of every setup still pending, as a save now sets it."""
	for name in frappe.get_all("Payment Method", filters={"status": "Pending Validation"}, pluck="name"):
		method = frappe.get_doc("Payment Method", name)
		method.db_set("pending_reason", method.get_pending_reason(), update_modified=False)
