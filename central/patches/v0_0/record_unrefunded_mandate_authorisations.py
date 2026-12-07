import re

import frappe

PAYMENT_ID = re.compile(r"Authorisation payment (pay_\w+) \([^)]*\) was not refunded")


def execute():
	"""Give each mandate whose authorisation refund was refused its payment id back."""
	comments = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Payment Method",
			"comment_type": "Comment",
			"content": ["like", "Authorisation payment pay_% was not refunded%"],
		},
		fields=["reference_name", "content"],
	)
	for comment in comments:
		match = PAYMENT_ID.search(frappe.utils.strip_html(comment.content or ""))
		if match and not frappe.db.get_value(
			"Payment Method", comment.reference_name, "authorisation_payment_id"
		):
			frappe.db.set_value(
				"Payment Method",
				comment.reference_name,
				"authorisation_payment_id",
				match.group(1),
				update_modified=False,
			)
