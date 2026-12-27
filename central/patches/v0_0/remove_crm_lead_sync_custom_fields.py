import frappe

CUSTOM_FIELDS = (
	"Central Settings-crm_lead_sync_section",
	"Central Settings-crm_lead_sync_enabled",
	"Central Settings-crm_lead_sync_products",
	"Site-crm_lead",
	"Site-crm_paid_update",
)


def execute() -> None:
	"""Delete the CRM lead sync Custom Fields, because Site and Central Settings now define them.
	Deleting a Custom Field keeps its column, so the saved values stay for the real field."""
	for name in CUSTOM_FIELDS:
		frappe.delete_doc("Custom Field", name, ignore_missing=True, force=True)
