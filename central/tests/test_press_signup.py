from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import set_encrypted_password

from central.api.signups import create_press_signup, login_press_signup
from central.tests.test_team_management import create_user

TOKEN = "press-token-for-tests"


class TestPressSignup(IntegrationTestCase):
	"""Frappe Cloud v1 hands a verified signup to Central and the browser follows a one-time link."""

	def setUp(self):
		frappe.set_user("Guest")
		set_encrypted_password("Central Settings", "Central Settings", TOKEN, "press_signup_token")
		self.product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "erpnext-" + frappe.generate_hash(length=6),
				"title": "ERPNext",
				"signup_app": "erpnext",
				"enabled": 1,
			}
		).insert(ignore_permissions=True)
		self.email = f"press.{frappe.generate_hash(length=8)}@example.test"
		self.enqueue = self.enterContext(patch("central.signups.press_signup.frappe.enqueue"))
		# The press server's IP says nothing about the customer, so billing must not follow it.
		self.enterContext(patch("central.geo.get_country_from_ip", return_value="United States"))

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_a_wrong_or_missing_token_is_refused(self):
		for token in ("wrong-token", ""):
			with self.subTest(token=token), self.assertRaises(frappe.AuthenticationError):
				self._sign_up(token=token)

		self.assertFalse(frappe.db.exists("User", self.email))

	def test_an_empty_token_setting_refuses_every_handoff(self):
		set_encrypted_password("Central Settings", "Central Settings", "", "press_signup_token")

		with self.assertRaises(frappe.AuthenticationError):
			self._sign_up(token="")

	def test_a_new_signup_gets_a_user_and_a_trial_team_billed_in_the_declared_country(self):
		result = self._sign_up(phone="+91-9876543210", aid="anon_123")

		self.assertEqual(result["user"], self.email)
		self.assertEqual(frappe.db.get_value("User", self.email, "full_name"), "Asha Rao")
		self.assertEqual(frappe.db.get_value("User", self.email, "phone"), "+91-9876543210")
		team = frappe.db.get_value(
			"Team", result["team"], ["owner_user", "landing_product", "utm_source"], as_dict=True
		)
		self.assertEqual(team.owner_user, self.email)
		self.assertEqual(team.landing_product, self.product.name)
		self.assertEqual(team.utm_source, "frappe-cloud-v1")
		self.assertEqual(frappe.db.get_value("Billing Profile", result["team"], "currency"), "INR")
		self.assertEqual(self.enqueue.call_args.kwargs["previous_id"], "anon_123")
		self.assertEqual(self.enqueue.call_args.kwargs["team"], result["team"])
		self.assertEqual(frappe.session.user, "Guest")

	def test_the_login_link_signs_in_once_and_opens_the_product_onboarding(self):
		key = parse_qs(urlparse(self._sign_up()["login_url"]).query)["key"][0]

		login_press_signup(key)

		self.assertEqual(frappe.session.user, self.email)
		location = urlparse(frappe.local.response["location"])
		self.assertEqual(location.path, "/dashboard/onboarding/site")
		self.assertEqual(parse_qs(location.query)["product"], [self.product.name])

		frappe.set_user("Guest")
		login_press_signup(key)

		self.assertEqual(frappe.session.user, "Guest")
		self.assertEqual(urlparse(frappe.local.response["location"]).path, "/dashboard/login")

	def test_an_existing_user_keeps_their_team(self):
		first = self._sign_up()
		frappe.set_user("Guest")

		second = self._sign_up()

		self.assertEqual(second["team"], first["team"])
		self.assertEqual(frappe.db.count("Team", {"owner_user": self.email}), 1)

	def test_a_disabled_user_is_refused(self):
		frappe.set_user("Administrator")
		create_user(self.email)
		frappe.db.set_value("User", self.email, "enabled", 0)
		frappe.set_user("Guest")

		with self.assertRaisesRegex(frappe.ValidationError, "This account is disabled"):
			self._sign_up()

	def _sign_up(self, token: str = TOKEN, **extra) -> dict:
		with patch("central.signups.press_signup.frappe.get_request_header", return_value=token):
			return create_press_signup(
				email=self.email,
				first_name="Asha",
				last_name="Rao",
				country="India",
				product=self.product.name,
				**extra,
			)
