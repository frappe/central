# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Admin actions for the accounting system: check the setup, and send records by hand."""

import frappe
from frappe import _

from central.api.models.billing_admin import (
	AccountingCheck,
	AccountingCustomerLink,
	AccountingPreview,
	AccountingPush,
	ManualSetupGap,
)
from central.billing import authz
from central.billing.ingester import setup


@frappe.whitelist()
def check_accounting_setup() -> list[AccountingCheck]:
	"""What exists in the accounting system and what does not. Writes nothing."""
	authz.require_operator()
	return [AccountingCheck(**row) for row in setup.check()]


@frappe.whitelist()
def get_manual_setup_gaps() -> list[ManualSetupGap]:
	"""The Billing Settings values an operator must set by hand, for the workspace banner."""
	from central.billing.platform import readiness

	authz.require_operator()
	return [ManualSetupGap(check=gap.check, detail=gap.detail) for gap in readiness.get_manual_setup_gaps()]


@frappe.whitelist(methods=["GET"])
def preview_accounting_sync(doctype: str, name: str) -> AccountingPreview:
	"""What sending this record to the accounting system would post. Writes nothing."""
	from central.billing.ingester import push

	authz.require_operator()
	return AccountingPreview.model_validate(push.preview(doctype, name))


@frappe.whitelist(methods=["POST"])
def send_to_accounting(doctype: str, name: str) -> AccountingPush:
	"""Send this record, and what it needs first, to the accounting system now."""
	from central.billing.ingester import push

	authz.require_operator()
	return AccountingPush(**push.push(doctype, name))


@frappe.whitelist(methods=["POST"])
def use_existing_customer(team: str, customer: str) -> AccountingCustomerLink:
	"""Use this customer of the accounting system for a team that has none yet."""
	from central.billing.ingester import customer as customer_sync

	authz.require_operator()
	customer_sync.use_customer(team, customer)
	return AccountingCustomerLink(
		**frappe.db.get_value(
			"Billing Profile", team, ["profile_id", "address_id", "contact_id"], as_dict=True
		)
	)


@frappe.whitelist(methods=["POST"])
def fetch_pdf_again(doctype: str, name: str) -> None:
	"""Drop the kept PDF of an invoice or top-up, so the next download renders it again."""
	from central.billing.ingester import pdfs

	authz.require_operator()
	if doctype not in pdfs.PDF_FIELDS:
		frappe.throw(_("A {0} has no PDF.").format(doctype))
	pdfs.forget_pdf(doctype, name)
