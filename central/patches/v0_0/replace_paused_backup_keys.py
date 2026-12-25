import frappe

from central.billing.catalog.subscriptions import latest_segment_by_subscription


def execute() -> None:
	"""Mark the servers whose billing is already paused, so the scheduler replaces their backup keys."""
	subscriptions = frappe.get_all(
		"Subscription",
		filters={"enabled": 0, "server_id": ["is", "set"]},
		fields=["name", "server_id"],
	)
	latest = latest_segment_by_subscription([row.name for row in subscriptions])
	paused = [
		row.server_id
		for row in subscriptions
		if row.name in latest and latest[row.name].change_type == "Paused"
	]
	if paused:
		filters = {"name": ["in", paused], "status": ["!=", "Terminated"]}
		frappe.db.set_value(
			"Virtual Machine", filters, "backup_key_state", "Replacing", update_modified=False
		)
