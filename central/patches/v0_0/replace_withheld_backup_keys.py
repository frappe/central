import frappe


def execute() -> None:
	"""A terminated server, and a server of a suspended team, must not keep a working backup key. Mark
	each one here. The scheduler makes the calls to Cargo, 100 servers at a time, not migrate."""
	suspended = frappe.get_all("Team", filters={"status": "Suspended"}, pluck="name")
	for filters in ({"status": "Terminated"}, {"team": ("in", suspended)}):
		frappe.db.set_value(
			"Virtual Machine", filters, "backup_key_state", "Replacing", update_modified=False
		)
