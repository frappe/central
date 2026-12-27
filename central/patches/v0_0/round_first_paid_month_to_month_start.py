import frappe
from frappe.query_builder.functions import DateFormat


def execute() -> None:
	"""A team's first paid month is the 1st of that month. Earlier code stored the start of the first paid invoice,
	which is later in the month when the invoice follows a cut."""
	month = frappe.qb.DocType("Customer Month")
	(
		frappe.qb.update(month)
		.set(month.first_paid_month, DateFormat(month.first_paid_month, "%Y-%m-01"))
		.where(DateFormat(month.first_paid_month, "%d") != "01")
	).run()
