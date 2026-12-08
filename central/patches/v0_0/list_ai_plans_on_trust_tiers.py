import frappe

from central.billing.catalog.taxonomy_setup import ensure_catalog_masters


def execute():
	"""Seed the AI plans, and add them to each trust tier that lists its plans. Such a tier would
	otherwise unlock none of them. A tier with no list already unlocks every plan."""
	# Imported here, so the patch still loads when the billing modules it uses change.
	from central.billing.catalog.server_plans import _allowlist
	from central.services.ai_plan import get_plan_names

	ensure_catalog_masters()
	ai_plans = get_plan_names()
	for level in frappe.get_all("Trust Tier Level", fields=["name", "allowed_plans"]):
		listed = _allowlist(level.allowed_plans)
		if listed and not ai_plans <= listed:
			plans = frappe.as_json(sorted(listed | ai_plans))
			frappe.db.set_value("Trust Tier Level", level.name, "allowed_plans", plans)
