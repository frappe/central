import frappe

from central.billing.states import transition


def execute() -> None:
	"""PayPal saves no payment method now. A PayPal setup left Pending Validation expires, and every PayPal
	setup that never finished counts as released: PayPal makes no payment token before a confirm, so nothing
	at PayPal needs to be removed."""
	now = frappe.utils.now_datetime()
	pending = frappe.get_all(
		"Payment Method", filters={"gateway": "Paypal", "status": "Pending Validation"}, pluck="name"
	)
	for name in pending:
		method = frappe.get_doc("Payment Method", name)
		transition(method, "Expired", reason="PayPal saves no payment method")
		method.setup_released_at = now
		# A patch runs as the system, and only billing code changes a method's status.
		method.save(ignore_permissions=True)

	frappe.db.set_value(
		"Payment Method",
		{"gateway": "Paypal", "validated_at": ["is", "not set"], "setup_released_at": ["is", "not set"]},
		"setup_released_at",
		now,
		update_modified=False,
	)
