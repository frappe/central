# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Billing Profile validation: GSTIN format + India state ↔ GST state code."""

import frappe

from central.billing.payments.profile import create_or_update_billing_profile
from central.billing.revenue import credits
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import (
	add_segment,
	ensure_team,
	ensure_trust_tier_level,
	make_billing_subscription,
	make_plan,
	make_user,
)
from central.patches.v0_0 import set_owner_name_as_default_legal_name

TEAM = "team-billing-profile"
OWNER_TEAM = "team-billing-profile-owner"
OWNER_EMAIL = "billing-profile-owner@example.com"
CLUSTER = "ap-south-1"
PLAN = "bundle-billing-profile"


def _profile(**overrides):
	values = {
		"doctype": "Billing Profile",
		"team": TEAM,
		"currency": "INR",
		"legal_name": f"{TEAM} Ltd",
		"address_line1": "1 Test Street",
		"city": "Pune",
		"state": "Maharashtra",
		"country": "India",
		"pincode": "411001",
	}
	values.update(overrides)
	if frappe.db.exists("Billing Profile", values["team"]):
		doc = frappe.get_doc("Billing Profile", values["team"])
		doc.update(values)
	else:
		doc = frappe.get_doc(values)
	doc.save(ignore_permissions=True)
	return doc


def _card(status: str) -> str:
	return (
		frappe.get_doc(
			{
				"doctype": "Payment Method",
				"team": TEAM,
				"gateway": "Stripe",
				"method_type": "Card",
				"status": status,
				"display_label": "Visa ····4242",
				"gateway_method_id": "pm_billing_profile",
				"gateway_customer_id": "cus_billing_profile",
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def _invoice(team=TEAM, currency="INR"):
	"""Minimal issued invoice so the team counts as "already invoiced"."""
	return frappe.get_doc(
		{
			"doctype": "Invoice",
			"team": team,
			"invoice_type": "Billable",
			"status": "Outstanding",
			"period_start": "2099-01-01",
			"period_end": "2099-01-31",
			"currency": currency,
			"subtotal": 100,
			"total": 100,
			"amount_paid": 0,
		}
	).insert(ignore_permissions=True)


class TestBillingProfile(IntegrationTestCase):
	def setUp(self):
		ensure_team(TEAM)
		frappe.db.delete("Invoice", {"team": TEAM})
		frappe.db.delete("Billing Profile", {"team": TEAM})

	def test_valid_gstin_matching_state_saves(self):
		doc = _profile(state="Maharashtra", gstin="27AAPFU0939F1ZV")
		self.assertEqual(doc.gstin, "27AAPFU0939F1ZV")

	def test_gstin_is_uppercased(self):
		doc = _profile(state="Maharashtra", gstin="27aapfu0939f1zv")
		self.assertEqual(doc.gstin, "27AAPFU0939F1ZV")

	def test_malformed_gstin_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			_profile(gstin="NOTAGSTIN")

	def test_gstin_state_code_must_match_selected_state(self):
		# 27 is Maharashtra; claiming Karnataka (29) must fail.
		with self.assertRaises(frappe.ValidationError):
			_profile(state="Karnataka", gstin="27AAPFU0939F1ZV")

	def test_gstin_requires_a_state(self):
		with self.assertRaises(frappe.ValidationError):
			_profile(state="", gstin="27AAPFU0939F1ZV")

	def test_unrecognised_india_state_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			_profile(state="Atlantis")

	def test_an_indian_mobile_is_kept_without_its_spacing(self):
		self.assertEqual(_profile(phone="+91 91234-56780").phone, "+919123456780")

	def test_an_indian_number_that_is_not_a_mobile_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			_profile(phone="1234567")

	def test_a_phone_abroad_needs_8_to_15_digits(self):
		self.assertEqual(
			_profile(country="Germany", currency="USD", phone="+49 30 1234567").phone, "+49301234567"
		)
		with self.assertRaises(frappe.ValidationError):
			_profile(country="Germany", currency="USD", phone="12ab")

	def test_a_stored_invalid_phone_does_not_block_another_change(self):
		profile = _profile()
		frappe.db.set_value("Billing Profile", TEAM, "phone", "1234567")
		profile.reload()
		profile.city = "Mumbai"
		profile.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Billing Profile", TEAM, "city"), "Mumbai")

	def test_non_india_skips_state_and_gstin_checks(self):
		# A free-text state and no GSTIN is fine outside India.
		doc = _profile(country="Germany", currency="USD", state="Hesse", gstin="")
		self.assertEqual(doc.state, "Hesse")

	def test_partial_profile_without_gstin_or_state_saves(self):
		# Profiles are often created incomplete (just team + currency); that must not throw.
		doc = _profile(state="", gstin="", legal_name="", address_line1="", city="", pincode="")
		self.assertEqual(doc.currency, "INR")

	def test_country_and_currency_editable_before_any_invoice(self):
		_profile(country="India", currency="INR")
		doc = _profile(country="Germany", currency="USD", state="Hesse", gstin="")
		self.assertEqual(doc.country, "Germany")
		self.assertEqual(doc.currency, "USD")

	def test_currency_locked_once_team_is_invoiced(self):
		_profile(country="Germany", currency="USD", state="Hesse", gstin="")
		_invoice(currency="USD")
		with self.assertRaises(frappe.ValidationError):
			_profile(currency="EUR")

	def test_country_locked_once_team_is_invoiced(self):
		_profile(country="Germany", currency="USD", state="Hesse", gstin="")
		_invoice(currency="USD")
		with self.assertRaises(frappe.ValidationError):
			_profile(country="France", state="Paris")

	def test_india_is_billed_only_in_inr(self):
		with self.assertRaises(frappe.ValidationError):
			_profile(country="India", currency="USD")

	def test_only_india_is_billed_in_inr(self):
		with self.assertRaises(frappe.ValidationError):
			_profile(country="Germany", currency="INR", state="Hesse", gstin="")

	def test_currency_change_refused_while_a_mandate_holds_the_old_one(self):
		_profile(country="India", currency="INR")
		frappe.get_doc(
			{
				"doctype": "Payment Method",
				"team": TEAM,
				"gateway": "Stripe",
				"method_type": "Card",
				"status": "Pending Validation",
				"mandate_currency": "INR",
				"mandate_max_amount": 15000,
			}
		).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			_profile(country="Germany", currency="USD", state="Hesse", gstin="")

	def test_currency_locked_while_a_server_is_priced_in_another(self):
		_profile(country="Germany", currency="USD", state="Hesse", gstin="")
		subscription = make_billing_subscription(TEAM, CLUSTER, make_plan(PLAN), currency="USD")
		add_segment(subscription, "Created", 50, "2026-06-01 00:00:00", plan=PLAN, currency="USD")

		with self.assertRaises(frappe.ValidationError):
			create_or_update_billing_profile(TEAM, country="India", currency="INR", state="Maharashtra")
		self.assertEqual(frappe.db.get_value("Billing Profile", TEAM, "currency"), "USD")

	def test_currency_locked_by_credit_on_every_save_path(self):
		_profile(country="India", currency="INR")
		credits.purchase(TEAM, 100, "INR")

		with self.assertRaises(frappe.ValidationError):
			create_or_update_billing_profile(TEAM, country="Germany", currency="USD", state="Hesse")
		self.assertEqual(frappe.db.get_value("Billing Profile", TEAM, "currency"), "INR")

	def test_a_held_card_locks_the_currency_and_a_failed_one_does_not(self):
		_profile(country="Germany", currency="USD", state="Hesse", gstin="")
		card = _card("Failed")

		create_or_update_billing_profile(TEAM, country="India", currency="INR", state="Maharashtra")
		self.assertEqual(frappe.db.get_value("Billing Profile", TEAM, "currency"), "INR")

		frappe.db.set_value("Payment Method", card, "status", "Active")
		with self.assertRaises(frappe.ValidationError):
			create_or_update_billing_profile(TEAM, country="Germany", currency="USD", state="Hesse")
		self.assertEqual(frappe.db.get_value("Billing Profile", TEAM, "currency"), "INR")

	def test_an_ended_or_free_trial_server_leaves_the_currency_free(self):
		_profile(country="India", currency="INR")
		make_plan(PLAN)
		ended = make_billing_subscription(TEAM, CLUSTER, PLAN)
		add_segment(ended, "Created", 0, "2026-06-01 00:00:00", plan=PLAN)
		add_segment(ended, "Cancelled", None, "2026-06-15 00:00:00")
		running = make_billing_subscription(TEAM, CLUSTER, PLAN)
		add_segment(running, "Created", 0, "2026-06-20 00:00:00", plan=PLAN)

		create_or_update_billing_profile(TEAM, country="Germany", currency="USD", state="Hesse")

		self.assertEqual(frappe.db.get_value("Billing Profile", TEAM, "currency"), "USD")

	def test_other_fields_still_editable_after_invoicing(self):
		# Legal name / address / GSTIN can change post-invoice — only the two
		# invoice-defining fields lock.
		_profile(country="India", currency="INR")
		_invoice()
		doc = _profile(legal_name="Renamed Ltd", address_line1="9 New Road", gstin="27AAPFU0939F1ZV")
		self.assertEqual(doc.legal_name, "Renamed Ltd")


class TestTierSetByHand(IntegrationTestCase):
	def setUp(self):
		ensure_team(TEAM)
		frappe.db.delete("Billing Profile", {"team": TEAM})
		frappe.db.delete("Billing Event", {"team": TEAM})
		self.entry = ensure_trust_tier_level("t1")
		self.higher = ensure_trust_tier_level("t2")
		_profile(trust_tier_level=self.entry)

	def test_tier_change_needs_a_reason(self):
		with self.assertRaises(frappe.ValidationError):
			_profile(trust_tier_level=self.higher)

	def test_tier_change_by_hand_is_pinned_and_logged(self):
		doc = _profile(trust_tier_level=self.higher, promotion_basis="Strategic account")

		self.assertTrue(doc.manual_override)
		self.assertEqual(doc.trust_tier, "t2")
		self.assertIsNotNone(doc.promoted_at)
		event = frappe.get_all(
			"Billing Event",
			filters={"team": TEAM, "event_type": "Trust Tier Changed"},
			fields=["from_state", "to_state", "reason"],
		)
		self.assertEqual(event[0].to_state, self.higher)
		self.assertEqual(event[0].reason, "Strategic account")

	def test_unpinning_drops_the_bespoke_cap(self):
		_profile(override_max_spend=50000, promotion_basis="Approved by finance")
		doc = _profile(manual_override=0)

		self.assertEqual(doc.override_max_spend, 0)

	def test_system_tier_change_is_not_pinned(self):
		doc = frappe.get_doc("Billing Profile", TEAM)
		doc.trust_tier_level = self.higher
		doc.flags.tier_set_by_system = True
		doc.save(ignore_permissions=True)

		self.assertFalse(doc.manual_override)
		self.assertEqual(doc.trust_tier, "t2")


def _owner() -> str:
	"""A team owner whose name is stored HTML-escaped, as an older signup stored it."""
	user = make_user(OWNER_EMAIL)
	# A save stores the name decoded, so the escaped form is written directly.
	frappe.db.set_value(
		"User",
		user,
		{"first_name": "Asha", "last_name": "D&apos;Souza", "full_name": "Asha D&apos;Souza"},
	)
	return user


class TestDefaultLegalName(IntegrationTestCase):
	def setUp(self):
		ensure_team(OWNER_TEAM, owner=_owner())
		frappe.db.delete("Invoice", {"team": OWNER_TEAM})
		frappe.db.delete("Billing Profile", {"team": OWNER_TEAM})

	def _legal_name_after_patch(self, legal_name: str) -> str:
		_profile(team=OWNER_TEAM, legal_name=legal_name)
		set_owner_name_as_default_legal_name.execute()
		return frappe.db.get_value("Billing Profile", OWNER_TEAM, "legal_name")

	def test_a_legal_name_saved_as_the_team_name_becomes_the_owner_name(self):
		for legal_name in ("Asha D'Souza's team", "asha's TEAM"):
			with self.subTest(legal_name=legal_name):
				frappe.db.delete("Billing Profile", {"team": OWNER_TEAM})
				self.assertEqual(self._legal_name_after_patch(legal_name), "Asha D'Souza")

	def test_an_invoiced_team_keeps_its_legal_name(self):
		_invoice(team=OWNER_TEAM)

		self.assertEqual(self._legal_name_after_patch("Asha's Team"), "Asha's Team")

	def test_a_company_name_ending_in_team_is_kept(self):
		self.assertEqual(self._legal_name_after_patch("Acme Systems Team"), "Acme Systems Team")
