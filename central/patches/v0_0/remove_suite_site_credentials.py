import frappe

DOCTYPE = "FrappeMail Service"
OLD_COLUMNS = ("site_url", "api_key", "api_secret", "backup_email")


def execute() -> None:
	"""Delete each service's Suite site credentials. Suite Cloud does not accept them, so an operator enters
	the tenant's own. Until then, servers still take the ready mailboxes."""
	frappe.db.delete("__Auth", {"doctype": DOCTYPE, "fieldname": "api_secret"})

	# `has_column` reads a cached list, which would fail a second run.
	drops = ", ".join(f"DROP COLUMN IF EXISTS `{column}`" for column in OLD_COLUMNS)
	frappe.db.sql_ddl(f"ALTER TABLE `tab{DOCTYPE}` {drops}")
