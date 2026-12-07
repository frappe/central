import frappe


def execute() -> None:
	"""Delete the bucket secrets Central kept. Cargo signs every request Central makes to a bucket,
	and the user saw each secret when it was made."""
	frappe.db.delete("__Auth", {"doctype": "Team Service", "fieldname": "secret_access_key"})
	frappe.db.sql_ddl("ALTER TABLE `tabTeam Service` DROP COLUMN IF EXISTS `secret_access_key`")
