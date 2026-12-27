import re

import frappe
from frappe import _

no_cache = 1


def get_context(context):
	"""The page that a closed or deleted trial site redirects to. The regional proxy sends a visitor
	here with the site's address and its state in the query."""
	context.no_cache = 1
	context.lang = frappe.local.lang
	context.state = "deleted" if frappe.form_dict.state == "deleted" else "closed"
	site = str(frappe.form_dict.site or "").lower()
	context.site = site if re.fullmatch(r"[a-z0-9.-]{1,253}", site) else _("this domain")
	context.support_url = frappe.db.get_single_value("Central Settings", "support_ticket_url")

	if context.state == "deleted":
		context.title = _("This site was deleted")
		context.message = _("The admin can download its backup from Frappe Cloud.")
		context.console_url = "/dashboard/servers?status=terminated"
	else:
		context.title = _("This free trial has ended")
		context.message = _("Your admin can upgrade from the trial or download its data in Frappe Cloud.")
		context.console_url = "/dashboard/trial-ended"
