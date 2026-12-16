import frappe
from frappe.query_builder import DocType

EARLY_BIRD_PLAN = "93f0tpmgra"


def execute() -> None:
	"""The Early Bird plan is only for direct signups in the console. An active trial that chose it
	converts onto the cheapest plan choice instead."""
	if frappe.db.exists("Plan", EARLY_BIRD_PLAN):
		frappe.db.set_value("Plan", EARLY_BIRD_PLAN, "console_only", 1)

	console_only_plans = frappe.get_all("Plan", filters={"console_only": 1}, pluck="name")
	if not console_only_plans:
		return

	site = DocType("Site")
	(
		frappe.qb.update(site)
		.set(site.conversion_plan, None)
		.where(site.trial_state == "Active")
		.where(site.conversion_plan.isin(console_only_plans))
	).run()
