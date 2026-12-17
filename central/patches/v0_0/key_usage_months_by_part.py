import frappe

# The key before a month could be cut by an invoice. It would refuse a second rated part of the month.
OLD_UNIQUE = "unique_usage_month"


def execute():
	if frappe.db.table_exists("Usage Month") and frappe.db.has_index("tabUsage Month", OLD_UNIQUE):
		frappe.db.sql_ddl("alter table `tabUsage Month` drop index `unique_usage_month`")
