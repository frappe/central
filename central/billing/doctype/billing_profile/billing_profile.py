# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import re
from datetime import date

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from central.billing import settings
from central.billing.catalog.subscriptions import team_active_segments
from central.billing.doctype.gateway_customer.gateway_customer import enqueue_details_sync
from central.billing.doctype.payment_method.payment_method import held_method_filters
from central.billing.india_gst import GST_STATE_CODES, INDIA
from central.billing.payments.payment_notices import notify_payment_date_changed
from central.iam import user_has_operator_bypass

# Once a team has been invoiced, these are frozen: invoices are denominated in the
# currency and taxed by the country in force when they were issued, so changing
# either would desync documents already sent to the customer.
_INVOICE_LOCKED_FIELDS = {"country": "country", "currency": "currency"}

# What an operator changes to move a team on the trust ladder by hand.
_TIER_FIELDS = ("trust_tier_level", "override_max_spend")

# GSTIN: 2-digit state + 10-char PAN + entity digit + 'Z' + checksum char.
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
# A phone the gateways accept: 8 to 15 digits with an optional leading +. An Indian
# mobile is 10 digits that start with 6 to 9, optionally after +91 or 91.
PHONE_RE = re.compile(r"^\+?[0-9]{8,15}$")
INDIAN_MOBILE_RE = re.compile(r"^(?:\+?91)?[6-9][0-9]{9}$")
_SYSTEM_SAVEPOINT = "billing_profile_system_save"
# The card is charged on a day from the 1st to the 10th, so a failed charge still has
# a retry before the team is suspended on the suspension day (Billing Settings).
DEFAULT_PAYMENT_DAY = 1
LAST_PAYMENT_DAY = 10
PAYMENT_DAY_CHANGES_PER_CYCLE = 2
REQUIRED_FIELDS = ("currency", "legal_name", "address_line1", "city", "country")
FIELD_LABELS = {
	"currency": "currency",
	"legal_name": "legal name",
	"address_line1": "address line 1",
	"city": "city",
	"country": "country",
}


def validate_gstin(gstin: str) -> bool:
	return bool(GSTIN_RE.match((gstin or "").strip().upper()))


def usable_phone(phone: str, country: str | None) -> str | None:
	"""The phone with spaces, brackets and dashes removed, or None when the gateways would refuse it."""
	phone = re.sub(r"[\s()-]", "", phone)
	return phone if _phone_pattern(country).match(phone) else None


def normalize_phone(phone: str, country: str | None) -> str:
	"""The phone with spaces, brackets and dashes removed. Throws when the gateways would refuse it."""
	if usable := usable_phone(phone, country):
		return usable
	frappe.throw(
		_("Enter a 10-digit mobile number.")
		if _is_india(country)
		else _("Enter a phone number of 8 to 15 digits, with the country code."),
		frappe.ValidationError,
	)


def _phone_pattern(country: str | None) -> re.Pattern:
	return INDIAN_MOBILE_RE if _is_india(country) else PHONE_RE


def _is_india(country: str | None) -> bool:
	return (country or "").strip() == INDIA


def get_team_currency(team: str) -> str:
	"""Return the billing profile currency, with the legacy segment fallback."""
	currency = frappe.db.get_value("Billing Profile", team, "currency")
	if currency:
		return currency

	segment_currency = next((row.currency for row in team_active_segments(team) if row.currency), None)
	return segment_currency or "INR"


def has_money_activity(team: str) -> bool:
	"""True once anything denominated in the team's currency exists: a credit ledger entry,
	a held payment method that has not failed, or an invoice. A failed method, such as an
	Indian card on a USD team, must leave the team free to switch to a currency it can pay in."""
	return bool(
		frappe.db.exists("Credit Ledger Entry", {"team": team})
		or frappe.get_all(
			"Payment Method",
			filters={"team": team, "status": ["not in", ["Failed", "Removed"]]},
			or_filters=held_method_filters(),
			limit=1,
		)
		or frappe.db.exists("Invoice", {"team": team})
	)


def get_payment_date(team: str, opened_on: date | str) -> date:
	"""The date an invoice opened on `opened_on` is charged: the team's payment day in that
	month, or `opened_on` itself when the run opened the invoice after that day."""
	opened_on = frappe.utils.getdate(opened_on)
	# A projection can run for a team that has no billing profile yet.
	day = frappe.db.get_value("Billing Profile", team, "payment_day") or DEFAULT_PAYMENT_DAY
	return max(opened_on, opened_on.replace(day=day))


def get_due_date(team: str, opened_on: date | str) -> date:
	"""The date an invoice that `team` opens on `opened_on` falls due."""
	return get_due_date_for(opened_on, get_payment_date(team, opened_on))


def get_due_date_for(opened_on: date | str, payment_date: date | str) -> date:
	"""The date an invoice opened on `opened_on` and charged on `payment_date` falls due: the
	invoice due days after it opens, and never before the day it is charged."""
	due_on = frappe.utils.getdate(frappe.utils.add_days(opened_on, settings.invoice_due_days()))
	return max(due_on, frappe.utils.getdate(payment_date))


def get_missing_fields(team: str) -> list[str]:
	if not frappe.db.exists("Billing Profile", team):
		return list(REQUIRED_FIELDS)

	return get_missing_fields_of(frappe.get_doc("Billing Profile", team))


def get_missing_fields_of(profile) -> list[str]:
	"""Missing required fields on an already-loaded profile row. No row means all."""
	if profile is None:
		return list(REQUIRED_FIELDS)
	return [field for field in REQUIRED_FIELDS if not str(profile.get(field) or "").strip()]


def get_field_labels(fields: list[str]) -> list[str]:
	return [FIELD_LABELS.get(field, field) for field in fields]


def get_missing_field_labels(team: str) -> list[str]:
	return get_field_labels(get_missing_fields(team))


def is_complete(team: str) -> bool:
	return not get_missing_fields(team)


def require_billing_profile(team: str, action: str) -> None:
	"""Require a complete legal and currency profile before a billable action."""
	missing = get_missing_field_labels(team)
	if missing:
		frappe.throw(
			_("Complete your billing profile before you can {0}. Missing: {1}.").format(
				action, ", ".join(missing)
			),
			frappe.ValidationError,
		)


class BillingProfile(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		address_id: DF.Data | None
		address_line1: DF.Data | None
		address_line2: DF.Data | None
		city: DF.Data | None
		collection_action_reason: DF.Data | None
		collection_mode: DF.Literal["Auto Charge", "Manual Checkout", "Prepaid", "Action Required"]
		contact_id: DF.Data | None
		country: DF.Link | None
		currency: DF.Link | None
		email: DF.Data | None
		gst_category: DF.Data | None
		gst_status: DF.Literal["", "Active", "Inactive", "Suspended", "Cancelled", "Invalid"]
		gst_status_checked_at: DF.Datetime | None
		gst_status_retry_after: DF.Datetime | None
		internal_reason: DF.SmallText | None
		is_internal: DF.Check
		gstin: DF.Data | None
		legal_name: DF.Data | None
		manual_override: DF.Check
		min_balance: DF.Currency
		payment_day: DF.Int
		payment_day_changes: DF.Int
		payment_day_changes_cycle: DF.Date | None
		override_max_spend: DF.Currency
		phone: DF.Data | None
		pincode: DF.Data | None
		profile_id: DF.Data | None
		promoted_at: DF.Datetime | None
		promotion_basis: DF.SmallText | None
		setup_lock_cleared_at: DF.Datetime | None
		spend_alert_threshold: DF.Currency
		state: DF.Autocomplete | None
		team: DF.Link
		team_owner: DF.ReadOnly | None
		trust_tier: DF.Data | None
		trust_tier_level: DF.Link | None
		upi_limit_choice: DF.Literal["Default", "Allowed", "Fixed"]
	# end: auto-generated types

	def onload(self):
		from central.billing import authz
		from central.billing.ingester import push
		from central.billing.payments import setup_lockout

		# Only an operator may clear the lock, so only an operator is told about it.
		is_shown = authz.is_operator() and setup_lockout.is_anyone_waiting(self.name)
		self.set_onload("setup_lock_wait", is_shown)
		self.set_onload("accounting_sync_actions", push.is_offered())

	def validate(self):
		self.validate_phone()
		self.validate_gstin()
		self.validate_india_state()
		self.lock_country_and_currency_after_invoicing()
		self.lock_currency_once_priced()
		self.validate_currency_matches_country()
		self.keep_mandates_in_the_billing_currency()
		self.pin_tier_set_by_hand()
		self.sync_tier_fields()
		self.validate_internal_flag()
		self.validate_payment_day()

	def after_insert(self):
		from central.billing.states import record_event

		record_event(self, "Billing Profile Created")

	def on_update(self):
		self.apply_internal_flag_change()
		# Before held invoices are released: releasing re-taxes them from the Tax Profile.
		self.apply_output_tax_on_country_change()
		self.release_held_invoices()
		self.refresh_gst_status_on_change()
		self.enqueue_profile_sync()
		enqueue_details_sync(self)
		self.apply_tier_change()
		notify_payment_date_changed(self)
		self.capture_details_saved()

	def capture_details_saved(self):
		"""Send the billing details step to the signup funnel once, when the customer first fills in
		what signup leaves out. A staging trial gets placeholder details, so it sends nothing."""
		from central.signups.funnel import capture_team_event

		# On insert, an earlier hook's db_set loads the new row itself as the doc before save.
		before = None if self.flags.in_insert else self.get_doc_before_save()
		if get_missing_fields_of(self) or not get_missing_fields_of(before):
			return
		if frappe.db.get_value("Team", self.team, "is_staging_trial"):
			return
		capture_team_event(
			"billing_details_saved", self.team, country=self.country, has_gstin=bool(self.gstin)
		)

	def validate_payment_day(self):
		if not 1 <= frappe.utils.cint(self.payment_day) <= LAST_PAYMENT_DAY:
			frappe.throw(
				_("Choose a payment day from the 1st to the {0}th of the month.").format(LAST_PAYMENT_DAY),
				frappe.ValidationError,
			)

	def get_payment_day_changes_left(self) -> int:
		"""Changes the customer can still make in the current billing cycle."""
		return max(0, PAYMENT_DAY_CHANGES_PER_CYCLE - self._changes_this_cycle())

	def _changes_this_cycle(self) -> int:
		"""Payment day changes made in the current billing cycle. A count stored for an
		earlier cycle is zero."""
		cycle = self.payment_day_changes_cycle
		if not cycle or frappe.utils.getdate(cycle) != frappe.utils.get_first_day(frappe.utils.nowdate()):
			return 0
		return frappe.utils.cint(self.payment_day_changes)

	def change_payment_day(self, day: int) -> None:
		"""Set the day the next invoice is charged on.

		1. The day is from the 1st to the 10th (`validate_payment_day`).
		2. The same day again is not a change.
		3. A team changes it at most `PAYMENT_DAY_CHANGES_PER_CYCLE` times in one billing
		   cycle. The count starts again when a new cycle starts.
		"""
		day = frappe.utils.cint(day)
		if day == frappe.utils.cint(self.payment_day):
			return

		if not self.get_payment_day_changes_left():
			frappe.throw(
				_(
					"You can change the payment date {0} times in a billing cycle. You can change it again next month."
				).format(PAYMENT_DAY_CHANGES_PER_CYCLE),
				frappe.ValidationError,
			)

		self.payment_day_changes = self._changes_this_cycle() + 1
		self.payment_day_changes_cycle = frappe.utils.get_first_day(frappe.utils.nowdate())
		self.payment_day = day

	def save_as_system(self, action: str) -> None:
		"""Save a change billing code makes for `action`. A stored field that no longer passes
		validation, such as an old GSTIN, is logged for an operator and does not fail the caller."""
		frappe.db.savepoint(_SYSTEM_SAVEPOINT)
		try:
			# Billing code makes this change for the system; the caller checked its own permission.
			self.save(ignore_permissions=True)
		except frappe.ValidationError:
			frappe.db.rollback(save_point=_SYSTEM_SAVEPOINT)
			frappe.log_error(title=f"Billing Profile {self.name} not saved: {action}")
			return
		frappe.db.release_savepoint(_SYSTEM_SAVEPOINT)

	def validate_currency_matches_country(self):
		"""India is billed only in INR, and only India is billed in INR."""
		if not self.country or not self.currency:
			return
		if (self.country.strip() == INDIA) == (self.currency == "INR"):
			return
		frappe.throw(
			_("A team in India is billed in INR.")
			if self.country.strip() == INDIA
			else _(
				"Only a team in India is billed in INR. Contact support to move a team billed in INR abroad."
			),
			frappe.ValidationError,
		)

	def keep_mandates_in_the_billing_currency(self):
		"""Refuse a currency change that would strand a payment method set up in the old one."""
		if self.is_new() or not self.has_value_changed("currency"):
			return
		stranded = frappe.get_all(
			"Payment Method",
			filters={
				"team": self.team,
				"status": ["!=", "Cancelled"],
				"mandate_currency": ["not in", ("", self.currency)],
			},
			pluck="display_label",
		)
		if stranded:
			frappe.throw(
				_("Remove the payment methods set up in the old currency before changing it: {0}.").format(
					", ".join(label or _("unnamed method") for label in stranded)
				),
				frappe.ValidationError,
			)

	def pin_tier_set_by_hand(self):
		"""Pin a tier or cap an operator sets, and require the reason for it."""
		if self.is_new() or self.flags.tier_set_by_system:
			return
		if not any(self.has_value_changed(field) for field in _TIER_FIELDS):
			return
		if not self.has_value_changed("promotion_basis") or not (self.promotion_basis or "").strip():
			frappe.throw(
				_("Write why the trust tier or spend cap changed in Tier Change Reason."),
				frappe.ValidationError,
			)
		self.manual_override = 1
		self.promoted_at = frappe.utils.now_datetime()

	def sync_tier_fields(self):
		"""Keep the tier name on the level, and drop a bespoke cap once the tier is unpinned."""
		self.trust_tier = (
			frappe.get_cached_value("Trust Tier Level", self.trust_tier_level, "tier")
			if self.trust_tier_level
			else None
		)
		if not self.manual_override:
			self.override_max_spend = 0

	def validate_internal_flag(self):
		"""1. Only an operator changes the flag, because it waives the team's invoices.
		2. An internal team states why."""
		before = self.get_doc_before_save()
		is_changed = bool(self.is_internal) != bool(before and before.is_internal)
		if is_changed and not user_has_operator_bypass():
			frappe.throw(_("Only an operator can mark a team as internal."), frappe.PermissionError)
		if self.is_internal and not (self.internal_reason or "").strip():
			frappe.throw(_("Write why this team is internal."), frappe.ValidationError)

	def apply_internal_flag_change(self):
		"""Log who marked or cleared the team as internal, and why. A new internal team's unpaid invoices are waived."""
		before = self.get_doc_before_save()
		if bool(self.is_internal) == bool(before and before.is_internal):
			return

		from central.billing.revenue.invoicing.lifecycle import waive_for_internal_team
		from central.billing.states import record_event

		record_event(
			self,
			"Internal Team Marked" if self.is_internal else "Internal Team Cleared",
			reason=self.internal_reason,
		)
		if self.is_internal:
			waive_for_internal_team(self.team)

	def apply_tier_change(self):
		"""Re-check mandate ceilings against the new cap and log who moved the tier."""
		before = self.get_doc_before_save()
		if not before or not any(
			self.has_value_changed(field) for field in (*_TIER_FIELDS, "manual_override")
		):
			return

		from central.billing.payments import mandates
		from central.billing.states import record_event

		mandates.reconcile_mandates_to_cap(self.team)
		record_event(
			self,
			"Trust Tier Changed",
			from_state=before.trust_tier_level,
			to_state=self.trust_tier_level,
			reason=self.promotion_basis,
			amount=self.override_max_spend,
		)

	def apply_output_tax_on_country_change(self):
		"""The output tax follows the country, so a corrected signup country is taxed right."""
		if not (self.has_value_changed("country") or self.has_value_changed("currency")):
			return
		if not frappe.db.exists("Tax Profile", self.team):
			return  # created with the right values when the profile is provisioned
		from central.billing.payments.provisioning import apply_output_tax_for_country

		apply_output_tax_for_country(self.team)

	def refresh_gst_status_on_change(self):
		"""A new GSTIN starts with no status and is looked up in the background."""
		from central.billing.revenue import gst_status

		if self.has_value_changed("gstin"):
			gst_status.forget(self)

	def enqueue_profile_sync(self):
		from central.billing.ingester.customer import enqueue_sync

		enqueue_sync(self)

	def release_held_invoices(self):
		"""Settle anything held back for these details once they are on file.

		On the doctype rather than one endpoint: the profile is completed from the
		dashboard, from the bench's own billing tab and from Desk, and an invoice
		stuck for a missing legal name must not depend on which door it came through.
		"""
		from central.billing.revenue.invoicing.run import release_held_drafts

		if is_complete(self.team):
			release_held_drafts(self.team)

	def lock_country_and_currency_after_invoicing(self):
		"""Freeze country and currency once the team has been invoiced.

		A backstop that holds no matter how the profile is saved (dashboard, admin,
		script); the dashboard also locks currency on any money activity. Legal name,
		address and GSTIN stay editable — only the two invoice-defining fields lock."""
		if self.is_new():
			return

		changed = [label for field, label in _INVOICE_LOCKED_FIELDS.items() if self.has_value_changed(field)]
		if not changed:
			return

		if not frappe.db.exists("Invoice", {"team": self.team}):
			return

		frappe.throw(
			_("This team has already been invoiced, so its billing {0} can no longer be changed.").format(
				_(" and ").join(changed)
			),
			frappe.ValidationError,
		)

	def lock_currency_once_priced(self):
		"""Freeze the currency once the team holds money in it, or runs a priced server in
		another one. A closed or unpriced segment, such as an ended free trial, does not count."""
		before = self.get_doc_before_save()
		if not self.currency or (before and before.currency == self.currency):
			return

		priced_elsewhere = any(
			segment.currency and segment.currency != self.currency and flt(segment.locked_rate) > 0
			for segment in team_active_segments(self.team)
		)
		if priced_elsewhere or (before and before.currency and has_money_activity(self.team)):
			frappe.throw(
				_(
					"This team already holds money or runs a server priced in its billing currency, so the currency can't change."
				),
				frappe.ValidationError,
			)

	def validate_phone(self):
		"""Razorpay refuses a mandate debit without a valid contact, so a phone it would
		refuse is caught here, where the customer can correct it. Only a phone being set is
		checked, so a stored one never blocks the system's own saves of the profile."""
		if not self.phone or not (self.is_new() or self.has_value_changed("phone")):
			return
		self.phone = normalize_phone(self.phone, self.country)

	def validate_gstin(self):
		if not self.gstin:
			return
		self.gstin = self.gstin.strip().upper()
		if not validate_gstin(self.gstin):
			frappe.throw(
				_("'{0}' is not a valid GSTIN (expected 15 characters, e.g. 27AAPFU0939F1ZV).").format(
					self.gstin
				),
				frappe.ValidationError,
			)

	def validate_india_state(self):
		"""For an Indian billing address, the state must come from the GST state
		list, and a GSTIN's first two digits must be that state's code."""
		if (self.country or "").strip() != INDIA:
			return

		state = (self.state or "").strip()
		if state and state not in GST_STATE_CODES:
			frappe.throw(
				_("'{0}' is not a recognised Indian state — pick one from the list.").format(state),
				frappe.ValidationError,
			)

		if self.gstin:
			if not state:
				frappe.throw(
					_("Select the GST registration state for an Indian GSTIN."), frappe.ValidationError
				)
			expected = GST_STATE_CODES[state]
			if self.gstin[:2] != expected:
				frappe.throw(
					_(
						"GSTIN state code '{0}' does not match {1} (code {2}). The first two digits of a GSTIN are the registration state's code."
					).format(self.gstin[:2], state, expected),
					frappe.ValidationError,
				)
