from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import frappe
import pyotp
from frappe.core.doctype.activity_log.feed import login_feed
from frappe.tests import IntegrationTestCase
from frappe.twofactor import get_default, get_otpsecret_for_, set_default

from central.api.auth import send_code, verify_code, verify_two_factor
from central.identity.email_code import EmailCode, EmailCodeError
from central.identity.two_factor import TwoFactorError
from central.patches.v0_0.clear_unfinished_authenticator_secrets import execute as clear_secrets
from central.signups.press_signup import PressSignup, open_signup
from central.tests.test_team_management import create_user
from central.tests.utils import set_policy_versions
from central.users import ensure_system_manager_two_factor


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
		# A finished setup emails the person, and a test site has no outgoing email account.
		self.enterContext(patch("central.identity.two_factor.frappe.sendmail"))
		self.enterContext(patch("frappe.local.request_ip", "203.0.113.7", create=True))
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

	def test_a_v1_signup_link_signs_a_customer_in(self):
		login = {"user": self.email, "product": "erpnext", "country": "India", "aid": None}

		with (
			patch("central.signups.press_signup.redeem_login_key", return_value=login),
			patch("central.signups.press_signup.create_trial_team"),
		):
			self.assertIn("/dashboard/onboarding/site", open_signup("key"))
		self.assertEqual(frappe.session.user, self.email)

	def test_staff_need_a_code_when_no_role_of_theirs_is_marked(self):
		role = frappe.get_doc({"doctype": "Role", "role_name": f"Unmarked {self.email}", "desk_access": 0})
		role.insert(ignore_permissions=True)
		self._make_staff(role.name)

		self.assertEqual(set(self._verify_email()), {"two_factor"})
		self._assert_v1_link_gives_no_session()

	def test_a_customer_with_a_marked_role_needs_a_code(self):
		frappe.db.set_value("Role", "Central User", "two_factor_auth", 1)

		self.assertEqual(set(self._verify_email()), {"two_factor"})

	def test_migrate_marks_system_manager_and_no_other_role(self):
		frappe.db.set_value("Role", "System Manager", "two_factor_auth", 0)
		others = {"name": ["!=", "System Manager"], "two_factor_auth": 1}
		before = frappe.get_all("Role", others, pluck="name", order_by="name")

		ensure_system_manager_two_factor()

		self.assertTrue(frappe.db.get_value("Role", "System Manager", "two_factor_auth"))
		self.assertEqual(frappe.get_all("Role", others, pluck="name", order_by="name"), before)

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

	def test_a_finished_setup_emails_the_person_once(self):
		self._make_staff()
		challenge = self._verify_email()["two_factor"]

		with patch("central.identity.two_factor.frappe.sendmail") as sendmail:
			verify_two_factor(challenge["token"], pyotp.TOTP(self._get_secret(challenge)).now())
			set_default(f"{self.email}_otplogin", 1)

		sendmail.assert_called_once()
		mail = sendmail.call_args.kwargs
		self.assertEqual(mail["recipients"], [self.email])
		html = frappe.render_template("templates/emails/notification.html", mail["args"])
		self.assertIn("203.0.113.7", html)
		self.assertIn(frappe.format(frappe.utils.nowdate(), {"fieldtype": "Date"}), html)
		self.assertNotIn(self._get_secret(challenge), html)

	def test_a_setup_on_frappes_page_emails_the_person(self):
		with patch("central.identity.two_factor.frappe.sendmail") as sendmail:
			set_default(f"{self.email}_otpsecret", "saved")
			sendmail.assert_not_called()
			set_default(f"{self.email}_otplogin", 1)

		self.assertEqual(sendmail.call_args.kwargs["recipients"], [self.email])

	def test_frappes_page_does_not_reuse_the_secret_of_an_abandoned_setup(self):
		self._make_staff()
		abandoned = self._get_secret(self._verify_email()["two_factor"])

		self.assertNotEqual(get_otpsecret_for_(self.email), abandoned)

	def test_the_patch_clears_only_unfinished_secrets(self):
		finished = f"finished.{self.email}"
		frappe.set_user("Administrator")
		create_user(finished)
		set_default(f"{finished}_otpsecret", "saved")
		set_default(f"{finished}_otplogin", 1)
		set_default(f"{self.email}_otpsecret", "saved")

		clear_secrets()

		self.assertIsNone(get_default(f"{self.email}_otpsecret"))
		self.assertEqual(get_default(f"{finished}_otpsecret"), "saved")

	def test_one_wrong_code_can_be_corrected_in_the_same_challenge(self):
		self._make_staff()
		challenge = self._verify_email()["two_factor"]
		with self.assertRaisesRegex(TwoFactorError, "That code is incorrect"):
			verify_two_factor(challenge["token"], self._get_wrong_code(challenge))

		signed_in = verify_two_factor(challenge["token"], pyotp.TOTP(self._get_secret(challenge)).now())

		self.assertEqual(signed_in["user"], self.email)

	def test_five_wrong_codes_end_the_challenge(self):
		self._make_staff()
		frappe.db.set_single_value("System Settings", "allow_consecutive_login_attempts", 10)
		challenge = self._verify_email()["two_factor"]
		wrong = self._get_wrong_code(challenge)
		for message in ["That code is incorrect"] * 4 + ["Too many incorrect codes"]:
			with self.assertRaisesRegex(TwoFactorError, message):
				verify_two_factor(challenge["token"], wrong)

		with self.assertRaisesRegex(TwoFactorError, "expired"):
			verify_two_factor(challenge["token"], pyotp.TOTP(self._get_secret(challenge)).now())
		self.assertEqual(self._get_sign_in_records("Failed"), ["Incorrect authenticator code"] * 5)

	def test_a_wrong_emailed_code_is_recorded_without_the_code(self):
		with patch("central.identity.email_code.frappe.sendmail"):
			send_code(self.email)
		with self.assertRaises(EmailCodeError):
			verify_code(self.email, "000000")

		self.assertEqual(self._get_sign_in_records("Failed"), ["Incorrect emailed code"])

	def test_the_sign_in_record_names_the_method(self):
		def login_as(user):
			frappe.set_user(user)
			login_feed(frappe._dict(user=user))

		self.login_manager.login_as.side_effect = login_as
		self._verify_email()
		self._make_staff()
		challenge = self._verify_email()["two_factor"]
		verify_two_factor(challenge["token"], pyotp.TOTP(self._get_secret(challenge)).now())

		first, second = self._get_sign_in_records("Success")
		self.assertTrue(first.endswith("logged in (emailed code)"))
		self.assertTrue(second.endswith("logged in (emailed code and authenticator code)"))

	def test_standard_users_are_answered_like_a_disabled_account(self):
		frappe.db.set_value("User", self.email, "enabled", 0)
		answers = {}
		for user in (self.email, "Administrator", "Guest"):
			email = f"{user.split('@')[0].lower()}.standard@example.test"
			frappe.db.set_value("User", user, "email", email)
			self.addCleanup(EmailCode(email).discard)
			with patch("central.users.frappe.sendmail") as notice:
				sent = send_code(email)["message"].replace(email, "")
			with self.assertRaises(EmailCodeError) as wrong:
				verify_code(email, "000000")
			with self.assertRaises(frappe.ValidationError) as right:
				with patch.object(EmailCode, "verify", return_value={}):
					verify_code(email, "123456")
			with self.assertRaises(frappe.ValidationError) as v1_link:
				PressSignup(email, "A", None, "India", "erpnext").get_or_create_user()
			answers[user] = (
				sent,
				notice.call_args.kwargs["subject"],
				str(wrong.exception),
				str(right.exception),
				str(v1_link.exception),
			)

		self.assertEqual(answers["Administrator"], answers[self.email])
		self.assertEqual(answers["Guest"], answers[self.email])
		self.login_manager.login_as.assert_not_called()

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

		self._assert_v1_link_gives_no_session()

	def _assert_v1_link_gives_no_session(self) -> None:
		login = {"user": self.email, "product": "erpnext", "country": "India", "aid": None}
		with patch("central.signups.press_signup.redeem_login_key", return_value=login):
			self.assertEqual(open_signup("key"), "/dashboard/login")
		self.login_manager.login_as.assert_not_called()

	def _get_sign_in_records(self, status: str) -> list[str]:
		return frappe.get_all(
			"Activity Log",
			{"user": self.email, "operation": "Login", "status": status},
			pluck="subject",
			order_by="creation asc",
		)

	def _make_staff(self, role: str = "Frappe Staff") -> None:
		frappe.set_user("Administrator")
		frappe.get_doc("User", self.email).add_roles(role)
		frappe.set_user("Guest")

	def _verify_email(self) -> dict:
		with patch("central.identity.email_code.frappe.sendmail"):
			send_code(self.email)
		return verify_code(self.email, EmailCode(self.email).pending["code"])

	def _get_secret(self, challenge: dict) -> str:
		return parse_qs(urlparse(challenge["setup_uri"]).query)["secret"][0]

	def _get_wrong_code(self, challenge: dict) -> str:
		return "000000" if pyotp.TOTP(self._get_secret(challenge)).now() != "000000" else "111111"
