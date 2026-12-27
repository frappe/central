from types import SimpleNamespace
from unittest.mock import patch

import dns.exception
import dns.name
import frappe
from frappe.tests import IntegrationTestCase

from central.api.auth import send_code, verify_code
from central.identity.email_code import EmailCode, EmailCodeError
from central.tests.test_team_management import _ensure_event_type, create_user
from central.tests.utils import central_limit, set_policy_versions
from central.users import count_new_account_from_ip
from central.www.dashboard import build_auth_context

SENDMAIL = "central.identity.email_code.frappe.sendmail"
RESOLVE_MX = "central.users.dns.resolver.resolve"


class TestAuth(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Guest")
		self.email = f"auth.{frappe.generate_hash(length=8)}@example.test"
		self.addCleanup(EmailCode(self.email).discard)
		set_policy_versions(self)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_a_new_email_gets_an_account_when_its_code_is_verified(self):
		with patch(SENDMAIL) as sendmail:
			send_code(self.email, "New Person")
		self.assertIn("signup code", sendmail.call_args.kwargs["subject"])
		self.assertEqual(sendmail.call_args.kwargs["args"]["heading"], "Create your Frappe Cloud account")
		self.assertFalse(frappe.db.exists("User", self.email))

		result = self._verify(self._code())

		self.assertEqual(result["user"], self.email)
		self.assertEqual(frappe.session.user, self.email)
		self.assertEqual(frappe.db.get_value("User", self.email, "user_type"), "Website User")
		self.assertEqual(frappe.db.get_value("User", self.email, "full_name"), "New Person")
		self.assertIn("Central User", frappe.get_roles(self.email))
		self.assertIsNone(EmailCode(self.email).pending)
		self.assertEqual(self._consent_sources(), ["Email Code"])

	def test_a_new_email_without_a_name_keeps_its_code_until_the_name_arrives(self):
		with patch(SENDMAIL):
			send_code(self.email)
		code = self._code()

		self.assertEqual(self._verify(code), {"needs_name": True})
		self.assertFalse(frappe.db.exists("User", self.email))

		self.assertEqual(self._verify(code, full_name="Late Name")["user"], self.email)
		self.assertEqual(frappe.db.get_value("User", self.email, "full_name"), "Late Name")

	def test_an_existing_email_signs_in_and_keeps_its_name(self):
		frappe.set_user("Administrator")
		create_user(self.email)
		frappe.set_user("Guest")

		with patch(SENDMAIL) as sendmail:
			response = send_code(self.email, "Another Name")
		self.assertIn("sign-in code", sendmail.call_args.kwargs["subject"])
		self.assertEqual(sendmail.call_args.kwargs["args"]["heading"], "Sign in to Frappe Cloud")

		signed_in = self._verify(self._code())
		self.assertEqual(signed_in["user"], self.email)
		# The console carries on without a reload, so it needs the new session's token.
		self.assertEqual(signed_in["csrf_token"], frappe.local.session.data.csrf_token)
		self.assertEqual(frappe.db.get_value("User", self.email, "first_name"), self.email.split("@")[0])
		self.assertEqual(response, {"message": f"We sent a code to {self.email}."})

	def test_a_sign_in_logs_consent_once_for_each_policy_version(self):
		frappe.set_user("Administrator")
		create_user(self.email)
		frappe.set_user("Guest")

		for _attempt in range(2):
			self._sign_in()
		self.assertEqual(self._consent_sources(), ["Sign In"])

		set_policy_versions(self, terms_version="terms-v2")
		self._sign_in()
		self.assertEqual(self._consent_sources(), ["Sign In", "Sign In"])

	def test_unset_policy_versions_do_not_stop_a_signup(self):
		set_policy_versions(self, terms_version=None, privacy_version=None)
		with patch(SENDMAIL):
			send_code(self.email, "New Person")
		self.assertEqual(self._verify(self._code())["user"], self.email)
		self.assertEqual(
			frappe.db.get_value("Consent Log", {"email": self.email}, ["source", "terms_version"]),
			("Email Code", ""),
		)

		self._sign_in()
		self.assertEqual(self._consent_sources(), ["Email Code"])

	def test_a_code_signs_in_once(self):
		with patch(SENDMAIL):
			send_code(self.email, "Once Only")
		code = self._code()
		self._verify(code)

		with self.assertRaises(EmailCodeError):
			self._verify(code)

	def test_wrong_codes_lock_the_email_and_a_resend_does_not_unlock_it(self):
		with patch(SENDMAIL):
			send_code(self.email, "Locked Out")
			code = self._code()
			wrong = "000000" if code != "000000" else "111111"
			for _ in range(EmailCode.get_max_attempts()):
				with self.assertRaises(EmailCodeError):
					self._verify(wrong)

			with self.assertRaises(EmailCodeError) as resend:
				send_code(self.email)
			with self.assertRaises(EmailCodeError):
				self._verify(code)

		self.assertIn("Too many incorrect codes", str(resend.exception))
		self.assertFalse(frappe.db.exists("User", self.email))

	def test_a_code_that_was_never_sent_is_refused(self):
		with self.assertRaises(EmailCodeError) as refused:
			self._verify("123456")

		self.assertIn("expired", str(refused.exception))

	def test_a_disabled_account_looks_like_any_other_email_and_gets_no_code(self):
		frappe.set_user("Administrator")
		create_user(self.email)
		frappe.db.set_value("User", self.email, "enabled", 0)
		frappe.set_user("Guest")

		with patch(SENDMAIL) as code_mail, patch("central.users.frappe.sendmail") as notice:
			response = send_code(self.email)

		self.assertEqual(response, {"message": f"We sent a code to {self.email}."})
		self.assertIn("disabled", notice.call_args.kwargs["subject"])
		code_mail.assert_not_called()

		from frappe.utils.jinja import get_email_from_template

		html, _text = get_email_from_template(
			notice.call_args.kwargs["template"], notice.call_args.kwargs["args"]
		)
		self.assertIn("Contact support to restore access.", html)

	def test_a_temporary_email_gets_no_code_and_no_account(self):
		"""A disposable domain, a Blocked Email Domain, their subdomains and a domain on a Blocked Mail
		Server get no code."""
		mail_server = [SimpleNamespace(exchange=dns.name.from_text("mx1.mail.wabblywabble.com."))]
		for email, mail_servers in (
			("new@mailinator.com", []),
			("new@inbox.mailinator.com", []),
			("new@jobkeeping.com", []),
			("new@hr.burner.example", []),
			("new@fresh-temp.example", mail_server),
		):
			with (
				self.subTest(email=email),
				central_limit("block_disposable_emails", 1),
				central_limit("blocked_email_domains", "Burner.example\n"),
				central_limit("blocked_mail_servers", "wabblywabble.com"),
				patch(RESOLVE_MX, return_value=mail_servers),
				patch(SENDMAIL) as sendmail,
				self.assertRaises(frappe.ValidationError),
			):
				send_code(email, "Temporary")

			sendmail.assert_not_called()
			self.assertFalse(frappe.db.exists("User", email))

	def test_a_temporary_email_signs_up_when_the_block_is_off(self):
		"""The block can be turned off."""
		email = f"auth.{frappe.generate_hash(length=8)}@mailinator.com"
		self.addCleanup(EmailCode(email).discard)
		with central_limit("block_disposable_emails", 0), patch(SENDMAIL) as sendmail:
			send_code(email, "Temporary")

		sendmail.assert_called_once()

	def test_a_failed_mail_server_lookup_lets_the_signup_through(self):
		"""DNS trouble never stops a signup."""
		email = f"auth.{frappe.generate_hash(length=8)}@example.com"
		self.addCleanup(EmailCode(email).discard)
		with (
			central_limit("blocked_mail_servers", "wabblywabble.com"),
			patch(RESOLVE_MX, side_effect=dns.exception.Timeout),
			patch(SENDMAIL) as sendmail,
		):
			send_code(email, "Timeout")

		sendmail.assert_called_once()

	def test_an_existing_account_on_a_temporary_email_still_gets_a_code(self):
		"""An existing account still signs in."""
		frappe.set_user("Administrator")
		email = create_user(f"auth.{frappe.generate_hash(length=8)}@mailinator.com")
		self.addCleanup(EmailCode(email).discard)
		frappe.set_user("Guest")
		with central_limit("block_disposable_emails", 1), patch(SENDMAIL) as sendmail:
			send_code(email)

		sendmail.assert_called_once()

	def test_the_code_limits_follow_central_settings(self):
		with patch(SENDMAIL), central_limit("sign_in_codes_per_email", 1):
			send_code(self.email, "One Code")
			with self.assertRaisesRegex(EmailCodeError, "Too many codes requested"):
				send_code(self.email, "One Code")

		with central_limit("sign_in_code_attempts", 1):
			with self.assertRaisesRegex(EmailCodeError, "incorrect"):
				self._verify("000000")
			with self.assertRaisesRegex(EmailCodeError, "Too many incorrect codes"):
				self._verify(self._code())

	def test_a_code_expires_after_the_system_settings_expiry(self):
		with patch("central.identity.email_code.frappe.get_system_settings", return_value=3):
			self.assertEqual(EmailCode.get_expiry_seconds(), 180)
		with patch("central.identity.email_code.frappe.get_system_settings", return_value=0):
			self.assertEqual(EmailCode.get_expiry_seconds(), 600)

	def test_a_disabled_account_and_an_unknown_email_answer_a_wrong_code_alike(self):
		frappe.set_user("Administrator")
		create_user(self.email)
		frappe.db.set_value("User", self.email, "enabled", 0)
		unknown = f"unknown.{frappe.generate_hash(length=8)}@example.test"
		self.addCleanup(EmailCode(unknown).discard)
		frappe.set_user("Guest")

		answers = []
		with patch(SENDMAIL), patch("central.users.frappe.sendmail"):
			for email in (self.email, unknown):
				send_code(email)
				with self.assertRaises(EmailCodeError) as wrong:
					verify_code(email, "000000")
				answers.append(str(wrong.exception))

		self.assertEqual(answers[0], answers[1])

	def test_an_account_disabled_after_its_code_was_sent_cannot_sign_in(self):
		frappe.set_user("Administrator")
		create_user(self.email)
		frappe.set_user("Guest")
		with patch(SENDMAIL):
			send_code(self.email)
		frappe.db.set_value("User", self.email, "enabled", 0)

		with self.assertRaises(frappe.ValidationError):
			self._verify(self._code())
		self.assertEqual(frappe.session.user, "Guest")

	def test_a_code_that_could_not_be_mailed_is_reported(self):
		with patch(SENDMAIL, side_effect=Exception("SMTP down")):
			with self.assertRaises(frappe.ValidationError) as refused:
				send_code(self.email, "Unsent")

		self.assertIn("could not send a code", str(refused.exception))
		code = EmailCode(self.email).pending["code"]
		logged = frappe.get_last_doc("Error Log", filters={"method": "Email code could not be sent"})
		self.assertIn("SMTP down", logged.error)
		self.assertNotIn(code, logged.error)

	def test_malformed_input_is_refused_before_anything_is_sent(self):
		# Keyword arguments, as a request sends them: Frappe type-checks those.
		with patch(SENDMAIL) as sendmail:
			for email in ("not-an-email", "one@example.test,two@example.test", "jane@example..com"):
				with self.assertRaises(frappe.ValidationError):
					send_code(email=email)
			for name in ("   ", "x" * 141):
				with self.assertRaises(frappe.ValidationError):
					send_code(email=self.email, full_name=name)
			with self.assertRaises(frappe.FrappeTypeError):
				send_code(email=[])
			with self.assertRaises(frappe.FrappeTypeError):
				send_code(email=self.email, full_name=["list"])
			with self.assertRaises(frappe.ValidationError):
				verify_code(self.email, "12345x")

		sendmail.assert_not_called()

	def test_the_email_states_the_code_and_its_expiry(self):
		with patch(SENDMAIL) as sendmail:
			send_code(self.email, "Template Person")

		html = frappe.render_template(
			"templates/emails/verification_code.html", sendmail.call_args.kwargs["args"]
		)
		self.assertIn(self._code(), html)
		self.assertIn(self._code(), sendmail.call_args.kwargs["subject"])
		self.assertIn("Create your Frappe Cloud account", html)
		self.assertIn("It expires in 10 minutes.", html)

	def test_a_branded_product_names_itself_in_the_code_email(self):
		frappe.set_user("Administrator")
		frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "raven-code",
				"title": "Raven",
				"signup_app": "raven",
				"use_own_email_branding": 1,
				"logo": "/files/raven.png",
			}
		).insert()
		self.addCleanup(frappe.delete_doc, "Product", "raven-code", force=True)
		frappe.set_user("Guest")

		with patch(SENDMAIL) as sendmail:
			send_code(self.email, "Branded Person", product="raven-code")

		html = frappe.render_template(
			"templates/emails/verification_code.html", sendmail.call_args.kwargs["args"]
		)
		self.assertIn("is your Raven signup code", sendmail.call_args.kwargs["subject"])
		self.assertIn("Create your Raven account", html)
		self.assertIn("/files/raven.png", html)
		self.assertNotIn("Frappe Cloud", html.split("fc-footer")[0])

	def test_sending_is_limited_per_email_whatever_its_spelling(self):
		spellings = [self.email, self.email.upper(), f" {self.email} ", self.email.title(), self.email]
		other = f"other.{frappe.generate_hash(length=8)}@example.test"
		self.addCleanup(EmailCode(other).discard)

		with patch(SENDMAIL) as sendmail:
			for spelling in spellings:
				send_code(spelling, "Limit Test")
			with self.assertRaisesRegex(EmailCodeError, "Too many codes requested"):
				send_code(self.email.upper(), "Limit Test")
			send_code(other, "Someone Else")

		self.assertEqual(sendmail.call_count, 6)

	def test_the_hourly_signup_cap_refuses_a_new_account(self):
		with patch(SENDMAIL):
			send_code(self.email, "Over The Cap")

		with patch("central.users.frappe.db.get_creation_count", return_value=300):
			with self.assertRaises(frappe.TooManyRequestsError):
				self._verify(self._code())
		self.assertIsNotNone(EmailCode(self.email).pending)

	def test_an_invited_email_signs_up_when_the_hourly_cap_is_full(self):
		frappe.set_user("Administrator")
		_ensure_event_type("member_joined")
		team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": "Invite Team {0}".format(frappe.generate_hash(length=6)),
				"owner_user": "Administrator",
				"members": [{"user": "Administrator", "role": "Owner", "status": "Active"}],
			}
		).insert()
		self.addCleanup(frappe.delete_doc, "Team", team.name, force=True)
		with patch("central.identity.doctype.team_invitation.team_invitation.frappe.sendmail"):
			frappe.get_doc(
				{
					"doctype": "Team Invitation",
					"team": team.name,
					"email": self.email,
					"role": "Developer",
				}
			).insert()
		frappe.set_user("Guest")

		with patch(SENDMAIL):
			send_code(self.email, "Invited Person")
		with (
			patch("central.users.frappe.db.get_creation_count", return_value=300),
			patch("central.users.count_new_account_from_ip") as count_new_account,
		):
			result = self._verify(self._code())

		count_new_account.assert_not_called()
		self.assertEqual(result["user"], self.email)
		self.assertTrue(frappe.db.exists("User", self.email))

	def test_one_ip_creates_at_most_the_new_account_limit(self):
		octets = [int(frappe.generate_hash(length=2), 16) % 250 for _ in range(2)]
		previous_request = getattr(frappe.local, "request", None)
		previous_ip = getattr(frappe.local, "request_ip", None)
		frappe.utils.set_request(path="/")
		frappe.local.request_ip = "10.0.{0}.{1}".format(*octets)

		try:
			with central_limit("new_accounts_per_ip_per_hour", 3):
				for _ in range(3):
					count_new_account_from_ip()
				with self.assertRaises(frappe.RateLimitExceededError):
					count_new_account_from_ip()
		finally:
			frappe.local.request = previous_request
			frappe.local.request_ip = previous_ip

	def test_signing_in_an_existing_user_does_not_count_against_the_ip(self):
		frappe.set_user("Administrator")
		create_user(self.email)
		frappe.set_user("Guest")

		with patch(SENDMAIL):
			send_code(self.email, "Existing Person")
		with patch("central.users.count_new_account_from_ip") as count_ip:
			result = self._verify(self._code())

		self.assertEqual(result["user"], self.email)
		count_ip.assert_not_called()

	def test_guest_context(self):
		context = build_auth_context()

		self.assertEqual(context["user"], "Guest")

	def _sign_in(self) -> dict:
		with patch(SENDMAIL):
			send_code(self.email)
		return self._verify(self._code())

	def _consent_sources(self) -> list[str]:
		return frappe.get_all(
			"Consent Log", filters={"email": self.email}, order_by="creation asc", pluck="source"
		)

	def _code(self) -> str:
		return EmailCode(self.email).pending["code"]

	def _verify(self, code: str, full_name: str | None = None) -> dict:
		with patch("frappe.local.login_manager", create=True) as login_manager:
			login_manager.login_as.side_effect = frappe.set_user
			return verify_code(self.email, code, full_name)
