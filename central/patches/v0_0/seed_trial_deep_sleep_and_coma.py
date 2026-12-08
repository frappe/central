import frappe

DEFAULT_DEEP_SLEEP_MINUTES = 60
DEFAULT_COMA_MINUTES = 1440


def execute():
	"""Give an existing site the trial deep sleep and coma its new fields default to.

	A field default applies when the Single document is first created, so a site that
	already had Central Settings reads the new fields as unset. Unset and a deliberate
	zero look the same to the reader, and zero means "off", so each value is written
	once here rather than guessed at every read."""
	if not frappe.db.get_single_value("Central Settings", "trial_deep_sleep_minutes"):
		frappe.db.set_single_value("Central Settings", "trial_deep_sleep_minutes", DEFAULT_DEEP_SLEEP_MINUTES)

	if not frappe.db.get_single_value("Central Settings", "trial_coma_minutes"):
		frappe.db.set_single_value("Central Settings", "trial_coma_minutes", DEFAULT_COMA_MINUTES)
