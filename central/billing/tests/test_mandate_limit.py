# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe

from central.billing.catalog.entitlements import recompute_trust_tier
from central.billing.gateways.base import MandateState, TokenState
from central.billing.payments import mandate_status, mandates
from central.billing.tests.test_mandates import CALLBACK, GATEWAY, TEAM, MandateTestBase, stub_adapter

# The entry tier's cap, so the most a new mandate can have in MandateTestBase.
CEILING = 100


def set_upi_limit_choice(test, team_choice: str, allowed_by_default: int = 0) -> None:
	"""Set the team's choice and the Billing Settings default, and put both back after the test.
	BillingTestCase commits, so the rollback alone does not undo a change to a stored row."""
	before = frappe.db.get_single_value("Billing Settings", "allow_upi_limit_choice")
	test.addCleanup(frappe.db.set_single_value, "Billing Settings", "allow_upi_limit_choice", before)
	test.addCleanup(frappe.db.set_value, "Billing Profile", TEAM, "upi_limit_choice", "Default")
	frappe.db.set_single_value("Billing Settings", "allow_upi_limit_choice", allowed_by_default)
	frappe.db.set_value("Billing Profile", TEAM, "upi_limit_choice", team_choice)


class TestChosenMandateLimit(MandateTestBase):
	def setUp(self):
		super().setUp()
		set_upi_limit_choice(self, "Allowed")

	def test_a_limit_is_registered_and_only_one_below_the_maximum_is_chosen(self):
		for limit, has_chosen_limit in ((CEILING, 0), (60, 1)):
			with self.subTest(limit=limit), stub_adapter() as adapter:
				result = mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x", max_amount=limit)

				self.assertEqual(adapter.setup_payment_method.call_args.args[1]["max_amount"], limit)
				self.assertEqual(self._limit(result["payment_method"]), (limit, has_chosen_limit))

	def test_a_limit_out_of_range_or_with_paise_is_refused_before_the_gateway(self):
		for limit in (0, CEILING + 1, 60.5):
			with self.subTest(limit=limit), stub_adapter() as adapter:
				with self.assertRaises(frappe.ValidationError):
					mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x", max_amount=limit)
				adapter.setup_payment_method.assert_not_called()

	def test_a_higher_tier_does_not_ask_to_authorise_a_chosen_limit_again(self):
		with stub_adapter():
			result = mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x", max_amount=60)
			mandates.confirm_mandate(result["payment_method"], CALLBACK)

		recompute_trust_tier(TEAM, paid_invoice_count=3, cumulative_paid=300)

		self.assertFalse(frappe.db.get_value("Payment Method", result["payment_method"], "reauth_required"))

	def _limit(self, payment_method: str) -> tuple:
		return frappe.db.get_value(
			"Payment Method", payment_method, ["mandate_max_amount", "has_chosen_limit"]
		)


class TestUpiLimitChoice(MandateTestBase):
	def test_the_team_choice_overrides_billing_settings(self):
		for allowed_by_default, team_choice, is_allowed in (
			(0, "Default", False),
			(0, "Allowed", True),
			(1, "Fixed", False),
		):
			set_upi_limit_choice(self, team_choice, allowed_by_default)
			with self.subTest(team_choice=team_choice), stub_adapter() as adapter:
				if is_allowed:
					mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x", max_amount=60)
					self.assertEqual(adapter.setup_payment_method.call_args.args[1]["max_amount"], 60)
					continue

				with self.assertRaises(frappe.ValidationError):
					mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x", max_amount=60)
				adapter.setup_payment_method.assert_not_called()
				# The maximum is not a choice, so a team that cannot choose may still send it.
				mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x", max_amount=CEILING)
				self.assertEqual(adapter.setup_payment_method.call_args.args[1]["max_amount"], CEILING)


class TestCeilingWithPaise(MandateTestBase):
	# A cap with its GST can carry paise, and Razorpay registers whole rupees only.
	def test_the_whole_rupee_ceiling_is_registered_stored_and_kept(self):
		with patch("central.billing.payments.payments.mandate_ceiling", return_value=11798.82):
			with stub_adapter() as adapter:
				adapter.get_token_state.return_value = TokenState(MandateState.CHARGEABLE, max_amount=11798.0)
				pm = mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x")["payment_method"]
				mandates.confirm_mandate(pm, CALLBACK)
			flagged = mandates.reconcile_mandates_to_cap(TEAM)

		self.assertEqual(adapter.setup_payment_method.call_args.args[1]["max_amount"], 11798)
		method = frappe.get_doc("Payment Method", pm)
		self.assertEqual(
			(method.status, method.mandate_max_amount, method.has_chosen_limit, method.reauth_required),
			("Active", 11798, 0, 0),
		)
		self.assertEqual(flagged, [])
		self.assertFalse(
			frappe.db.count("Billing Event", {"subject": pm, "event_type": mandates.LIMIT_LOWERED_EVENT})
		)
		self.assertFalse(
			frappe.db.count(
				"Billing Notification Log", {"event_type": "Mandate Limit Lowered", "reference_name": pm}
			)
		)


class TestBankConfirmedLimit(MandateTestBase):
	def test_a_lower_bank_limit_is_kept_and_the_team_is_told_once(self):
		# The bank confirms the token later, at 80, and the daily check reads it again.
		with stub_adapter() as adapter:
			adapter.get_token_state.return_value = TokenState(MandateState.WAITING, max_amount=80.0)
			pm = mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x")["payment_method"]
			mandates.confirm_mandate(pm, CALLBACK)
			notices = {"team": TEAM, "event_type": "Mandate Limit Lowered", "reference_name": pm}
			lowered = {"subject": pm, "event_type": mandates.LIMIT_LOWERED_EVENT}

			with self.subTest("a waiting token's limit changes nothing"):
				self.assertEqual(self._limit(pm), ("Pending Validation", 100, 0))
				self.assertFalse(frappe.db.count("Billing Notification Log", notices))
				self.assertFalse(frappe.db.count("Billing Event", lowered))

			adapter.get_token_state.return_value = TokenState(MandateState.CHARGEABLE, max_amount=80.0)
			mandate_status.recheck_token(pm)

		self.assertEqual(self._limit(pm), ("Active", 80, 1))
		self.assertEqual(frappe.db.count("Billing Notification Log", notices), 1)
		events = frappe.get_all("Billing Event", lowered, pluck="payload")
		self.assertEqual(
			[frappe.parse_json(payload) for payload in events],
			[{"requested_limit": 100, "confirmed_limit": 80}],
		)

		with self.subTest("a higher limit read later is not kept"):
			method = frappe.get_doc("Payment Method", pm)
			mandates.keep_confirmed_limit(method, 150.0)

			self.assertEqual((method.mandate_max_amount, method.has_chosen_limit), (80, 1))
			self.assertEqual(frappe.db.count("Billing Event", lowered), 1)

	def test_a_live_mandate_keeps_a_lower_limit_from_a_later_token_read(self):
		for status in ("Active", "Paused"):
			with self.subTest(status=status), stub_adapter():
				pm = mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x")["payment_method"]
				mandates.confirm_mandate(pm, CALLBACK)
				frappe.db.set_value("Payment Method", pm, {"status": status, "reauth_required": 1})
				token = TokenState(MandateState.CHARGEABLE, max_amount=80.0)
				lowered = {"subject": pm, "event_type": mandates.LIMIT_LOWERED_EVENT}
				notices = {"event_type": "Mandate Limit Lowered", "reference_name": pm}

				mandate_status.apply_mandate_status(pm, token, actor="webhook")
				mandate_status.apply_mandate_status(pm, token, actor="webhook")

				self.assertEqual(self._limit(pm), ("Active", 80, 1))
				self.assertFalse(frappe.db.get_value("Payment Method", pm, "reauth_required"))
				self.assertEqual(frappe.db.count("Billing Event", lowered), 1)
				self.assertEqual(frappe.db.count("Billing Notification Log", notices), 1)
			# The next setup pays from the same UPI handle.
			frappe.delete_doc("Payment Method", pm, force=True)

	def _limit(self, payment_method: str) -> tuple:
		return frappe.db.get_value(
			"Payment Method", payment_method, ["status", "mandate_max_amount", "has_chosen_limit"]
		)
