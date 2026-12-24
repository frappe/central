from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import frappe
import pyotp
from frappe.tests import IntegrationTestCase
from frappe.twofactor import get_default, get_otpsecret_for_

from central.api.auth import send_code, verify_code, verify_two_factor
from central.identity.email_code import EmailCode
from central.identity.two_factor import TwoFactorError
from central.signups.press_signup import open_signup
from central.tests.test_team_management import create_user
from central.tests.utils import set_policy_versions


class TestTwoFactor(IntegrationTestCase):
	"""Staff need an authenticator code after the emailed code. Customers do not."""

	def setUp(self):
		self.email = f"two-factor.{frappe.generate_hash(length=8)}@example.test"
		create_user(self.email)
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)
		set_policy_versions(self)
		self.addCleanup(EmailCode(self.email).discard)
		self.login_manager = self.enterContext(patch("frappe.local.login_manager", create=True))
		self.login_manager.login_as.side_effect = frappe.set_user
		frappe.set_user("Guest")

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_a_customer_signs_in_with_the_emailed_code_only(self):
		self.assertEqual(self._verify_email()["user"], self.email)

	def test_a_new_signup_needs_the_emailed_code_only(self):
		self.email = f"signup.{frappe.generate_hash(length=8)}@example.test"
		self.addCleanup(EmailCode(self.email).discard)

		with patch("central.identity.email_code.frappe.sendmail"):
			send_code(self.email, "New Person")
		result = verify_code(self.email, EmailCode(self.email).pending["code"])

		self.assertEqual(result["user"], self.email)
		self.assertTrue(result["csrf_token"])

	def test_staff_get_no_session_from_the_emailed_code(self):
		self._make_staff()

		result = self._verify_email()

		self.assertEqual(set(result), {"two_factor"})
		self.assertEqual(frappe.session.user, "Guest")
		self.login_manager.login_as.assert_not_called()

	def test_the_setting_turns_the_step_off(self):
		self._make_staff()
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 0)

		self.assertEqual(self._verify_email()["user"], self.email)

	def test_the_first_sign_in_sets_up_the_app_and_the_next_one_does_not(self):
		self._make_staff()
		challenge = self._verify_email()["two_factor"]
		secret = self._get_secret(challenge)

		signed_in = verify_two_factor(challenge["token"], pyotp.TOTP(secret).now())

		self.assertEqual(signed_in["user"], self.email)
		self.assertTrue(signed_in["csrf_token"])
		self.assertEqual(frappe.session.user, self.email)
		frappe.set_user("Guest")
		self.assertIsNone(self._verify_email()["two_factor"]["setup_uri"])
		self.assertEqual(get_otpsecret_for_(self.email), secret)

	def test_a_wrong_code_does_not_sign_in_or_finish_the_setup(self):
		self._make_staff()
		challenge = self._verify_email()["two_factor"]

		with self.assertRaises(TwoFactorError):
			verify_two_factor(challenge["token"], self._get_wrong_code(challenge))

		self.assertEqual(frappe.session.user, "Guest")
		self.assertFalse(get_default(f"{self.email}_otplogin"))

	def test_a_challenge_and_its_code_work_once(self):
		self._make_staff()
		challenge = self._verify_email()["two_factor"]
		code = pyotp.TOTP(self._get_secret(challenge)).now()
		verify_two_factor(challenge["token"], code)
		frappe.set_user("Guest")

		for token in (challenge["token"], self._verify_email()["two_factor"]["token"]):
			with self.assertRaises(TwoFactorError):
				verify_two_factor(token, code)

	def test_a_new_setup_replaces_the_secret_of_an_abandoned_one(self):
		self._make_staff()
		abandoned = self._verify_email()["two_factor"]
		current = self._verify_email()["two_factor"]

		self.assertNotEqual(self._get_secret(abandoned), self._get_secret(current))
		with self.assertRaises(TwoFactorError):
			verify_two_factor(current["token"], pyotp.TOTP(self._get_secret(abandoned)).now())

	def test_wrong_codes_lock_the_user_across_challenges(self):
		self._make_staff()
		frappe.db.set_single_value("System Settings", "allow_consecutive_login_attempts", 2)
		for _attempt in range(3):
			challenge = self._verify_email()["two_factor"]
			with self.assertRaises(TwoFactorError):
				verify_two_factor(challenge["token"], self._get_wrong_code(challenge))

		challenge = self._verify_email()["two_factor"]
		with self.assertRaises(frappe.SecurityException):
			verify_two_factor(challenge["token"], pyotp.TOTP(self._get_secret(challenge)).now())

	def test_a_user_disabled_during_the_step_is_refused(self):
		self._make_staff()
		challenge = self._verify_email()["two_factor"]
		frappe.db.set_value("User", self.email, "enabled", 0)

		with self.assertRaises(frappe.ValidationError):
			verify_two_factor(challenge["token"], pyotp.TOTP(self._get_secret(challenge)).now())
		self.assertEqual(frappe.session.user, "Guest")

	def test_an_unknown_token_is_refused(self):
		with self.assertRaises(TwoFactorError):
			verify_two_factor("unknown", "123456")

	def test_a_v1_signup_link_does_not_skip_the_step(self):
		self._make_staff()
		login = {"user": self.email, "product": "erpnext", "country": "India", "aid": None}

		with patch("central.signups.press_signup.redeem_login_key", return_value=login):
			self.assertEqual(open_signup("key"), "/dashboard/login")
		self.login_manager.login_as.assert_not_called()

	def _make_staff(self) -> None:
		frappe.set_user("Administrator")
		frappe.get_doc("User", self.email).add_roles("Frappe Staff")
		frappe.set_user("Guest")

	def _verify_email(self) -> dict:
		with patch("central.identity.email_code.frappe.sendmail"):
			send_code(self.email)
		return verify_code(self.email, EmailCode(self.email).pending["code"])

	def _get_secret(self, challenge: dict) -> str:
		return parse_qs(urlparse(challenge["setup_uri"]).query)["secret"][0]

	def _get_wrong_code(self, challenge: dict) -> str:
		return "000000" if pyotp.TOTP(self._get_secret(challenge)).now() != "000000" else "111111"
