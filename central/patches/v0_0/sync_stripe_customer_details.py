import frappe


def execute() -> None:
	"""Stripe customers were created with a name and email only. Send each one the Billing Profile name
	and address, which Stripe India reads for an export charge. The calls run in a job, not in migrate."""
	frappe.enqueue(
		"central.billing.doctype.gateway_customer.gateway_customer.sync_all_details",
		queue="long",
		timeout=3600,
		enqueue_after_commit=True,
	)
