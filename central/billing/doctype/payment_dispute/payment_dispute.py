# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class PaymentDispute(Document):
	pass


def on_doctype_update() -> None:
	# One record per dispute: a gateway sends each dispute's events more than once.
	frappe.db.add_unique(
		"Payment Dispute", ["gateway", "dispute_id"], constraint_name="unique_gateway_dispute"
	)
	# The dashboards count disputes by the month they opened and closed.
	frappe.db.add_index("Payment Dispute", ["opened_at"])
	frappe.db.add_index("Payment Dispute", ["status", "closed_at"])
