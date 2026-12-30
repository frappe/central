from unittest.mock import patch

import frappe
from frappe.core.doctype.user.user import update_password
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from central.tests.test_iam import ensure_user
from central.tests.test_staff_viewer import ensure_staff_viewer

STOPPED = ("Revoked", "Invalid", 0)
WORKING = ("Active", "Valid", 1)


class TestStaffCredentials(IntegrationTestCase):
	def setUp(self) -> None:
		frappe.set_user("Administrator")
		self.staff = ensure_staff_viewer("credentials.staff@example.test")
		self.customer = ensure_user("credentials.customer@example.test")
		self.names = {user: self.make_credentials(user) for user in (self.staff, self.customer)}

	def tearDown(self) -> None:
		frappe.set_user("Administrator")

	def make_credentials(self, user: str) -> tuple[str, str, str]:
		client = frappe.get_doc(
			{
				"doctype": "OAuth Client",
				"app_name": "Credentials Test",
				"scopes": "all",
				"redirect_uris": "https://app.example.test/callback",
				"default_redirect_uri": "https://app.example.test/callback",
			}
		).insert()
		token = frappe.get_doc(
			{
				"doctype": "OAuth Bearer Token",
				"client": client.name,
				"user": user,
				"scopes": "all",
				"access_token": frappe.generate_hash(),
				"refresh_token": frappe.generate_hash(),
				"expires_in": 3600,
				"status": "Active",
			}
		).insert()
		code = frappe.get_doc(
			{
				"doctype": "OAuth Authorization Code",
				"client": client.name,
				"user": user,
				"scopes": "all",
				"authorization_code": frappe.generate_hash(),
				"validity": "Valid",
			}
		).insert()
		team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"Credentials {frappe.generate_hash(length=6)}",
				"owner_user": user,
				"members": [{"user": user, "role": "Owner", "status": "Active"}],
			}
		).insert()
		key = frappe.get_doc(
			{
				"doctype": "API Key",
				"title": "Script",
				"user": user,
				"team": team.name,
				"expires_at": add_to_date(now_datetime(), days=1),
				"scopes": [{"category": "Servers", "access": "Read"}],
				"api_secret": frappe.generate_hash(),
			}
		).insert()
		return token.name, code.name, key.name

	def get_states(self, user: str) -> tuple:
		token, code, key = self.names[user]
		return (
			frappe.db.get_value("OAuth Bearer Token", token, "status"),
			frappe.db.get_value("OAuth Authorization Code", code, "validity"),
			frappe.db.get_value("API Key", key, "enabled"),
		)

	def test_a_frappe_api_key_stops_with_the_other_staff_credentials(self) -> None:
		for user, expected in ((self.staff, None), (self.customer, "key-of-customer")):
			with self.subTest(user=user):
				frappe.db.set_value("User", user, "api_key", "key-of-customer")
				doc = frappe.get_doc("User", user)
				doc.new_password = frappe.generate_hash()
				doc.save()
				self.assertEqual(frappe.db.get_value("User", user, "api_key"), expected)

	def test_becoming_staff_stops_the_credentials_from_before(self) -> None:
		user = ensure_user("credentials.joining@example.test")
		self.names[user] = self.make_credentials(user)
		frappe.db.set_value("User", user, "api_key", "key-from-before")

		frappe.get_doc("User", user).add_roles("Frappe Staff")

		self.assertEqual(self.get_states(user), STOPPED)
		self.assertIsNone(frappe.db.get_value("User", user, "api_key"))

	def test_a_password_set_on_the_user_form_stops_only_staff_credentials(self) -> None:
		for user, expected in ((self.staff, STOPPED), (self.customer, WORKING)):
			with self.subTest(user=user):
				doc = frappe.get_doc("User", user)
				doc.last_name = "Renamed"
				doc.save()
				self.assertEqual(self.get_states(user), WORKING)

				doc.new_password = frappe.generate_hash()
				doc.save()
				self.assertEqual(self.get_states(user), expected)

	def test_a_password_reset_link_stops_only_staff_credentials(self) -> None:
		login_manager = getattr(frappe.local, "login_manager", None)
		self.addCleanup(setattr, frappe.local, "login_manager", login_manager)
		for user, expected in ((self.staff, STOPPED), (self.customer, WORKING)):
			with self.subTest(user=user):
				key = frappe.get_doc("User", user)._reset_password().split("key=")[1]
				frappe.local.login_manager = frappe._dict(login_as=lambda user: None)
				update_password(frappe.generate_hash(), key=key)
				self.assertEqual(self.get_states(user), expected)

	def test_an_authenticator_reset_stops_only_staff_credentials(self) -> None:
		method = frappe.get_attr(frappe.override_whitelisted_method("frappe.twofactor.reset_otp_secret"))
		self.enterContext(patch("frappe.twofactor.enqueue"))
		self.addCleanup(frappe.db.set_single_value, "System Settings", "enable_two_factor_auth", 0)
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)

		frappe.set_user(self.customer)
		with self.assertRaises(frappe.PermissionError):
			method(self.staff)
		self.assertEqual(self.get_states(self.staff), WORKING)

		frappe.set_user("Administrator")
		for user, expected in ((self.staff, STOPPED), (self.customer, WORKING)):
			with self.subTest(user=user):
				method(user)
				self.assertEqual(self.get_states(user), expected)
