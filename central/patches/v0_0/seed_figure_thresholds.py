import frappe

# (figure, better when, watch at, act at)
LEVELS = (
	("Overdue Invoices", "Lower", 1, 5),
	("Failed Invoices", "Lower", 1, 3),
	("Stuck Webhooks", "Lower", 1, 5),
	("Payment Success", "Higher", 95, 85),
	("Free Credit Expiring in 30 Days (Share)", "Lower", 50, 80),
	("Profit or Loss per Month", "Higher", 0, -200000),
)


def execute():
	"""Give Business Summary and Billing Ops their first status levels, unless a site already set some.

	The rows go in directly, so a Billing Settings check unrelated to them cannot stop the patch."""
	if frappe.db.exists("Billing Figure Threshold", {"parent": "Billing Settings"}):
		return
	for idx, (figure, better, watch_at, act_at) in enumerate(LEVELS, start=1):
		frappe.get_doc(
			{
				"doctype": "Billing Figure Threshold",
				"parent": "Billing Settings",
				"parenttype": "Billing Settings",
				"parentfield": "figure_thresholds",
				"idx": idx,
				"figure": figure,
				"better": better,
				"watch_at": watch_at,
				"act_at": act_at,
			}
		).db_insert()
	frappe.clear_document_cache("Billing Settings", "Billing Settings")
