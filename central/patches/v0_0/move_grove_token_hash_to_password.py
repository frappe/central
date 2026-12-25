import frappe


def execute() -> None:
	"""Grove Token Hash is a Password now: a save moves the stored hash into the password store
	and leaves the mask in its place."""
	frappe.get_single("AI Settings").save()
