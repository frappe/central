import frappe


def execute() -> None:
	"""Give the new partner discount settings their defaults. Frappe does not set a default on a
	Single that exists, so the partner discount would skip the customers a partner pays for."""
	frappe.db.set_single_value(
		"Central Settings",
		{"partner_discount_lines": "All Lines", "is_paid_customer_usage_discounted": 1},
	)
