# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Customer dashboard endpoints (issues #26, #18).

Every endpoint is auto-scoped to the caller's team via Central's capability IAM
(ADR 0004): reads require `billing:view`, mutations `billing:manage`. A member
without the capability — including the cluster Agent key — is rejected, and
passing another team's name is never silently widened. Cross-team admin data
lives on the admin dashboard (#19) behind the operator (System Manager) bypass.

Split into domain modules (account / invoices / methods) with shared helpers;
this package re-exports the public API so every `billing.api.dashboard.*` path
stays stable.
"""

from central.billing.api.dashboard.account import (
	get_billing_geo,
	get_billing_profile,
	get_billing_settings,
	get_billing_standing,
	get_collection_status,
	get_team_overview,
	get_trust_tier,
	recheck_gst_status,
	save_billing_profile,
	save_billing_settings,
	set_collection_mode,
	whoami,
)
from central.billing.api.dashboard.catalog import (
	get_eligible_plans,
)
from central.billing.api.dashboard.credit_transfers import (
	list_credit_transfers,
	object_to_credit_transfer,
	request_credit_transfer,
)
from central.billing.api.dashboard.invoices import (
	confirm_invoice_checkout,
	confirm_topup,
	create_topup_order,
	credit_ledger,
	download_invoice_pdf,
	download_topup_receipt,
	get_credit_balance,
	get_fallback_offer,
	get_forecast,
	get_invoice,
	get_topup_options,
	list_invoices,
	list_payment_attempts,
	list_subscriptions,
	pause_subscription,
	pay_invoice,
	pay_invoice_checkout,
	resume_subscription,
	set_subscription_project,
)
from central.billing.api.dashboard.methods import (
	confirm_card,
	confirm_payment_method_order,
	get_payment_method_options,
	get_setup_wait,
	initiate_card_setup,
	list_payment_methods,
	remove_payment_method,
	reorder_payment_methods,
	set_default_payment_method,
	setup_payment_method_order,
)
from central.billing.api.dashboard.outlook import (
	get_next_payment,
	get_payment_schedule,
)
from central.billing.api.dashboard.projects import (
	create_project,
	list_projects,
	rename_project,
	set_project_enabled,
	set_project_spending_limit,
)
from central.billing.api.dashboard.reports import (
	export_csv,
	get_spend_history,
	get_statement,
	get_tax_summary,
	list_refunds,
)
from central.billing.api.dashboard.services import (
	get_metered_services,
	subscribe_metered_service,
)
from central.billing.api.dashboard.spend import (
	get_cycle_costs,
)

__all__ = [
	"confirm_card",
	"confirm_invoice_checkout",
	"confirm_payment_method_order",
	"confirm_topup",
	"create_project",
	"create_topup_order",
	"credit_ledger",
	"download_invoice_pdf",
	"download_topup_receipt",
	"export_csv",
	"get_billing_geo",
	"get_billing_profile",
	"get_billing_settings",
	"get_billing_standing",
	"get_collection_status",
	"get_credit_balance",
	"get_cycle_costs",
	"get_eligible_plans",
	"get_fallback_offer",
	"get_forecast",
	"get_invoice",
	"get_metered_services",
	"get_next_payment",
	"get_payment_method_options",
	"get_payment_schedule",
	"get_setup_wait",
	"get_spend_history",
	"get_statement",
	"get_tax_summary",
	"get_team_overview",
	"get_topup_options",
	"get_trust_tier",
	"initiate_card_setup",
	"list_credit_transfers",
	"list_invoices",
	"list_payment_attempts",
	"list_payment_methods",
	"list_projects",
	"list_refunds",
	"list_subscriptions",
	"object_to_credit_transfer",
	"pause_subscription",
	"pay_invoice",
	"pay_invoice_checkout",
	"recheck_gst_status",
	"remove_payment_method",
	"rename_project",
	"reorder_payment_methods",
	"request_credit_transfer",
	"resume_subscription",
	"save_billing_profile",
	"save_billing_settings",
	"set_collection_mode",
	"set_default_payment_method",
	"set_project_enabled",
	"set_project_spending_limit",
	"set_subscription_project",
	"setup_payment_method_order",
	"subscribe_metered_service",
	"whoami",
]
