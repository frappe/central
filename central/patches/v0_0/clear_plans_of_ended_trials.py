import frappe


def execute():
	"""A plan on an Ended trial now keeps its site once the team pays, so it must be one the customer
	chose after the end. Trials that ended before that rule kept the plan chosen while they ran."""
	frappe.db.set_value(
		"Site", {"trial_state": "Ended", "conversion_plan": ["is", "set"]}, "conversion_plan", None
	)
