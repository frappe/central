import frappe

SETTINGS = "Central Settings"


def execute() -> None:
	"""Delete the saved CRM API key and secret. Central signs its calls to CRM with the Bridge key."""
	frappe.db.delete("Singles", {"doctype": SETTINGS, "field": ("in", ("crm_api_key", "crm_api_secret"))})
	frappe.db.delete("__Auth", {"doctype": SETTINGS, "name": SETTINGS, "fieldname": "crm_api_secret"})
	frappe.clear_document_cache(SETTINGS, SETTINGS)
