import frappe


def execute() -> None:
	"""Turn Enable Affiliates on for a site that saved Central Settings before the flag existed."""
	if "enable_affiliates" not in frappe.db.get_singles_dict("Central Settings"):
		frappe.db.set_single_value("Central Settings", "enable_affiliates", 1)
