import frappe


def execute() -> None:
	"""Give an existing site the trial CPU burst defaults. A Single gets a new field's default only
	when it is first created, and an unset baseline reads as 0, which gives trials their full CPU."""
	stored = frappe.db.get_singles_dict("Central Settings")
	for fieldname, value in (("trial_baseline_cpu_millicores", 250), ("trial_cpu_window_minutes", 15)):
		if fieldname not in stored:
			frappe.db.set_single_value("Central Settings", fieldname, value)
