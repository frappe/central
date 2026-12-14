import frappe
from frappe import _

from central.api.models.teams import GrantCreditResponse
from central.billing import settings
from central.billing.payments.provisioning import grant_welcome_credits, has_owner_received_welcome_credits
from central.billing.revenue.credits import get_balance, grant_promotional_credits
from central.billing.revenue.tax import is_internal_team
from central.signups.eligibility import get_owner_team_names, get_team_open_trial, has_active_payment_method


def on_payment_method_update(doc, method: str | None = None) -> None:
	"""Grant the welcome credit and convert the team's trials when its payment method becomes active. A gateway
	creates every method as Pending Validation, so activation is always a status change."""
	before = doc.get_doc_before_save()
	if doc.status != "Active" or not before or before.status == "Active":
		return

	# Checked before the conversion, which closes the team's open trials.
	if is_welcome_credit_due(doc.team):
		grant_welcome_credits(doc.team, doc.instrument_fingerprint)

	# A failed conversion must not undo the payment method, so it runs once this save commits.
	# The daily trial job converts any trial that this job leaves behind.
	frappe.enqueue(
		"central.signups.trial.convert_team",
		team=doc.team,
		enqueue_after_commit=True,
		job_id=f"trial-convert-team:{doc.team}",
		deduplicate=True,
	)


def is_welcome_credit_due(team: str) -> bool:
	"""A team earns the welcome credit with its first payment method, unless its owner started a
	free trial on any team: the trial is the owner's free start. A trial counts from its creation
	request, before Central records its site. A failed creation gave nothing, so it does not count."""
	teams = get_owner_team_names(team)
	has_trial_site = frappe.db.exists("Site", {"team": ["in", teams], "trial_state": ["is", "set"]})
	has_trial_creation = frappe.db.exists(
		"Resource Action",
		{
			"team": ["in", teams],
			"action": "create",
			"is_free_trial": 1,
			"status": ["not in", ("Failed", "Timed Out")],
		},
	)
	return not (has_trial_site or has_trial_creation)


@frappe.whitelist(methods=["POST"])
def grant_credit(team: str, amount: float, validity_days: int, note: str) -> GrantCreditResponse:
	"""Operator action: grant promotional credit, such as a beta credit, to `team` now.

	It counts as the owner's welcome credit, so the team gets no welcome credit later."""
	frappe.only_for("System Manager")
	if amount <= 0 or validity_days <= 0:
		frappe.throw(_("Enter a positive amount and a positive validity."))

	currency = frappe.db.get_value("Billing Profile", team, "currency")
	if not currency:
		frappe.throw(_("Team {0} has no billing currency yet.").format(team))

	expires_on = frappe.utils.add_days(frappe.utils.nowdate(), validity_days)
	return GrantCreditResponse(
		**grant_promotional_credits(team, amount, currency, note=note, expires_on=expires_on)
	)


def get_purchase_state(team: str) -> dict:
	"""What the console shows before a server is bought: whether a payment method is needed,
	the welcome credit the first one adds, and the open trial it converts. The server checks
	again on create."""
	collection_mode = frappe.db.get_value("Billing Profile", team, "collection_mode")
	is_required = bool(
		frappe.get_cached_value("Central Settings", "Central Settings", "require_payment_method")
		and collection_mode != "Manual Checkout"
		and not is_internal_team(team)
		and not has_active_payment_method(team)
		and get_balance(team)["balance"] <= 0
	)
	return {
		"payment_method_required": is_required,
		"welcome_credit": get_welcome_credit_offer(team),
		"open_trial": get_team_open_trial(team),
	}


def get_welcome_credit_offer(team: str) -> dict | None:
	"""The welcome credit the team's first active payment method adds, or None."""
	currency = frappe.db.get_value("Billing Profile", team, "currency")
	amount = settings.welcome_credit_amount(currency) if currency else 0
	if not amount or has_owner_received_welcome_credits(team, lock=False) or not is_welcome_credit_due(team):
		return None

	return {
		"amount": amount,
		"currency": currency,
		"validity_days": settings.promotional_credit_validity_days(),
	}
