from unittest.mock import patch

import frappe
from frappe.auth import validate_auth
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request

from central.api.identity import create_api_key
from central.iam import clear_grants_cache
from central.identity.api_access import validate_staff_network
from central.tests.test_iam import ensure_user

CUSTOMER_PATHS = (
	"/api/method/central.api.identity.my_teams",
	"/api/v2/method/central.api.identity.my_teams",
	"/api/v1/method/central.api.identity.my_teams/",
	"/api/method/login",
	"/api/method/logout",
	"/api/method/upload_file",
	"/api/v2/method/upload_file",
	"/api/method/frappe.translate.get_boot_translations",
	"/api/method/frappe.realtime.get_user_info",
	"/api/method/frappe.realtime.has_permission",
	"/api/method/frappe.integrations.oauth2.authorize",
	"/api/method/frappe.email.queue.unsubscribe",
)
REFUSED_PATHS = (
	"/api/resource/Team",
	"/api/resource/User/Administrator",
	"/api/v2/document/Team",
	"/api/v2/document/Team/some-team/method/invite_member",
	"/api/v2/method/Team/invite_member",
	"/api/method/run_doc_method",
	"/api/v2/method/run_doc_method",
	"/api/method/frappe.client.get_list",
	"/api/method/frappe.client.set_value",
	"/api/method/frappe.desk.reportview.get",
	"/api/method/frappe.integrations.oauth2_logins.login_via_google",
	"/api/method/central.api.identity.my_teams/frappe.client.get_list",
	"/printview",
	"/printpreview",
)


class TestAPIAccess(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.customer = ensure_user("api.access.customer@example.test")
		team = {
			"doctype": "Team",
			"team_name": "API Access",
			"owner_user": cls.customer,
			"members": [{"user": cls.customer, "role": "Owner", "status": "Active"}],
		}
		cls.team = frappe.get_doc(team).insert().name

	def setUp(self):
		self.request = getattr(frappe.local, "request", None)
		self.login_manager = getattr(frappe.local, "login_manager", None)

	def tearDown(self):
		frappe.local.api_key = None
		frappe.local.request = self.request
		frappe.local.login_manager = self.login_manager
		frappe.set_user("Administrator")

	def call(self, user: str, path: str, method: str = "GET", headers: dict | None = None) -> None:
		"""Authenticate a request the way Frappe does before it runs any route."""
		frappe.set_user(user)
		frappe.local.login_manager = frappe._dict(user=user)
		set_request(path=path, method=method, headers=headers or {})
		clear_grants_cache()
		validate_auth()

	def test_a_customer_or_guest_calls_only_customer_methods(self):
		for user in (self.customer, "Guest"):
			for path in CUSTOMER_PATHS:
				with self.subTest(user=user, path=path):
					self.call(user, path)

			for path in REFUSED_PATHS:
				with self.subTest(user=user, path=path), self.assertRaises(frappe.PermissionError):
					self.call(user, path)

	def test_a_guest_calls_a_guest_central_method(self):
		self.call("Guest", "/api/method/central.api.teams.get_invitation")

	def test_a_system_user_calls_any_api(self):
		for path in REFUSED_PATHS:
			with self.subTest(path=path):
				self.call("Administrator", path)

	def test_pages_files_and_preflight_pass(self):
		for path in ("/dashboard/servers", "/login", "/assets/central/logo.svg", "/files/logo.png", "/api"):
			with self.subTest(path=path):
				self.call("Guest", path)

		self.call(self.customer, "/api/resource/Team", method="OPTIONS")

	def test_an_api_key_reaches_central_methods_only(self):
		frappe.set_user(self.customer)
		token = create_api_key(self.team, "access check", 30, {"Servers": "Read"})["token"]
		headers = {"Authorization": f"token {token}", "Frappe-Authorization-Source": "API Key"}

		self.call("Guest", "/api/v2/method/central.api.servers.registry", headers=headers)
		self.assertEqual(frappe.session.user, self.customer)

		with self.assertRaises(frappe.PermissionError):
			self.call("Guest", "/api/resource/Team", headers=headers)

	def test_a_refused_request_is_logged_with_the_user_and_path(self):
		with patch.object(frappe, "logger") as logger, self.assertRaises(frappe.PermissionError):
			self.call(self.customer, "/api/resource/Team")

		message = logger.return_value.warning.call_args.args[0]
		self.assertIn(self.customer, message)
		self.assertIn("Website User", message)
		self.assertIn("/api/resource/Team", message)

	def test_report_only_logs_and_lets_the_request_through(self):
		with (
			patch.dict(frappe.conf, {"api_allowlist_report_only": 1}),
			patch.object(frappe, "logger") as logger,
		):
			self.call(self.customer, "/api/v2/document/Team")

		logger.assert_called_once_with("central.api_access")
		self.assertIn("/api/v2/document/Team", logger.return_value.warning.call_args.args[0])


class TestStaffNetwork(IntegrationTestCase):
	VPN_ADDRESS = "100.100.0.3"
	PUBLIC_ADDRESS = "203.0.113.9"
	PATH = "/api/method/central.api.identity.my_teams"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.customer = ensure_user("staff.network.customer@example.test")
		cls.desk_staff = ensure_user("staff.network.desk@example.test")
		frappe.get_doc("User", cls.desk_staff).add_roles("Support Operator")
		cls.website_staff = ensure_user("staff.network.website@example.test")
		frappe.get_doc("User", cls.website_staff).add_roles("Atlas Host Access")

	def setUp(self):
		self.request = getattr(frappe.local, "request", None)
		self.enterContext(patch.dict(frappe.conf, {"staff_networks": ["100.100.0.0/20"]}))

	def tearDown(self):
		frappe.local.request = self.request
		frappe.set_user("Administrator")

	def call(self, user: str, forwarded_for: str, path: str = PATH) -> None:
		frappe.set_user(user)
		set_request(path=path, headers={"X-Forwarded-For": forwarded_for})
		validate_staff_network()

	def test_customers_and_guests_pass_from_anywhere(self):
		for user in (self.customer, "Guest"):
			with self.subTest(user=user):
				self.call(user, self.PUBLIC_ADDRESS)

	def test_staff_pass_only_from_the_staff_network(self):
		self.assertEqual(frappe.db.get_value("User", self.desk_staff, "user_type"), "System User")
		for user in (self.desk_staff, self.website_staff, "Administrator"):
			with self.subTest(user=user):
				self.call(user, self.VPN_ADDRESS)
				with self.assertRaisesRegex(frappe.AuthenticationError, "staff VPN"):
					self.call(user, self.PUBLIC_ADDRESS)

	def test_a_client_cannot_choose_its_address(self):
		with self.assertRaises(frappe.AuthenticationError):
			self.call(self.desk_staff, f"{self.VPN_ADDRESS}, {self.PUBLIC_ADDRESS}")

		self.call(self.desk_staff, f"{self.PUBLIC_ADDRESS}, {self.VPN_ADDRESS}")

	def test_realtime_calls_pass(self):
		self.call(self.desk_staff, self.PUBLIC_ADDRESS, path="/api/method/frappe.realtime.get_user_info")

	def test_off_without_staff_networks(self):
		with patch.dict(frappe.conf, {"staff_networks": None}):
			self.call(self.desk_staff, self.PUBLIC_ADDRESS)
