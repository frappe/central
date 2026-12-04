import frappe


def execute() -> None:
	"""Make Razorpay the default gateway for INR (ADR 0029).

	The save clears the default on the Stripe INR row. That row stays, so Stripe INR
	methods keep charging and earlier Stripe payments still refund on Stripe."""
	name = frappe.db.get_value("Payment Gateway", {"adapter_key": "Razorpay"})
	if not name:
		return

	gateway = frappe.get_doc("Payment Gateway", name)
	row = next((row for row in gateway.currencies if row.currency == "INR"), None)
	if row is None or row.is_default or not (gateway.is_enabled and gateway.credentials_validated_at):
		return

	row.is_default = 1
	gateway.save()
