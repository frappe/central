import frappe


def execute():
	"""Give an existing site the default Blocked Mail Servers. A site that already lists some keeps them."""
	if frappe.db.get_single_value("Central Settings", "blocked_mail_servers"):
		return

	default = frappe.get_meta("Central Settings").get_field("blocked_mail_servers").default
	frappe.db.set_single_value("Central Settings", "blocked_mail_servers", default)
