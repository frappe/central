import json

import frappe

from central.billing.gateways.registry import adapter_class
from central.billing.payments.disputes import DISPUTE_EVENTS, attempt_for, record_dispute


def execute():
	"""Record a Payment Dispute for each dispute webhook received before the DocType existed."""
	events = frappe.get_all(
		"Webhook Event",
		filters={"event_type": ["in", DISPUTE_EVENTS]},
		fields=["gateway", "raw_payload", "occurred_at", "creation"],
		order_by="creation",
	)
	adapters = dict(frappe.get_all("Payment Gateway", fields=["name", "adapter_key"], as_list=True))
	for event in events:
		dispute = adapter_class(adapters.get(event.gateway)).dispute_from_event(
			json.loads(event.raw_payload or "{}")
		)
		attempt = attempt_for(dispute and dispute["payment_id"], event.gateway)
		if attempt:
			record_dispute(dispute, attempt, at=event.occurred_at or event.creation)
