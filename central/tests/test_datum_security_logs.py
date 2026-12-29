import json
from datetime import timedelta
from itertools import chain, repeat
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from central.integrations.datum import LOG_SOURCES, LogPublisher, publish_logs

SOURCES = {source.doctype: source for source in LOG_SOURCES}
EMAIL = "datum-security@example.com"
OPERATOR_EMAIL = "datum-operator@example.com"


def get_lines(doctype: str, since: timedelta = timedelta(minutes=1)) -> list[dict]:
	"""The lines that the job would send for the records of the last minute."""
	source = SOURCES[doctype]._replace(delay=timedelta())
	frappe.cache.set_value(source.cursor_key, str(now_datetime() - since))
	rows = LogPublisher("any", source).get_new_rows()
	frappe.cache.delete_value(source.cursor_key)
	return source.get_lines(source, rows)


class TestSecurityLogs(IntegrationTestCase):
	def setUp(self) -> None:
		self.user = self.create_user(EMAIL)
		self.assertNotEqual(self.user.name, EMAIL)

	def sign_in(self, user: str, status: str) -> None:
		log = frappe.get_doc(
			doctype="Activity Log", user=user, subject="Test", operation="Login", status=status
		).insert(ignore_permissions=True, ignore_links=True)
		self.addCleanup(log.delete)

	def test_a_sign_in_shows_the_email_and_never_a_typed_password(self) -> None:
		self.sign_in(self.user.name, "Success")
		self.sign_in("MyPassword123", "Failed")

		lines = get_lines("Activity Log")
		people = {(line["attributes"]["user"], line["attributes"]["status"]) for line in lines}
		self.assertLessEqual({(EMAIL, "Success"), ("unknown", "Failed")}, people)
		self.assertNotIn("MyPassword123", json.dumps(lines))
		self.assertEqual({line["message"] for line in lines}, {"Login"})

	def create_user(self, email: str, *roles: str):
		user = frappe.get_doc(doctype="User", email=email, first_name="Datum", send_welcome_email=0)
		for role in roles:
			user.append("roles", {"role": role})
		user.flags.random_id = True
		return user.insert(ignore_permissions=True)

	def test_an_old_account_that_gets_a_role_shows_the_role_and_who_gave_it(self) -> None:
		operator = self.create_user(OPERATOR_EMAIL, "System Manager")
		self.user.db_set("creation", "2026-01-01 00:00:00", update_modified=False)

		def save_as_operator(change) -> list[tuple]:
			with self.set_user(operator.name):
				user = frappe.get_doc("User", self.user.name)
				change(user)
				user.save(ignore_permissions=True, ignore_version=False)
			lines = [line["attributes"] for line in get_lines("Version")]
			return [(x["owner"], x["docname"], x["new_roles"]) for x in lines if "new_roles" in x]

		def replace_role(user) -> None:
			next(row for row in user.roles if row.role == "Script Manager").role = "System Manager"

		given = save_as_operator(lambda user: user.append("roles", {"role": "Script Manager"}))
		self.assertIn((OPERATOR_EMAIL, EMAIL, "Script Manager"), given)
		self.assertIn((OPERATOR_EMAIL, EMAIL, "System Manager"), save_as_operator(replace_role))

	def test_an_account_created_with_an_admin_role_shows_as_a_system_user(self) -> None:
		self.create_user(OPERATOR_EMAIL, "System Manager")
		accounts = {
			line["attributes"]["email"]: line["attributes"]["user_type"] for line in get_lines("User")
		}
		self.assertEqual(accounts[OPERATOR_EMAIL], "System User")
		self.assertEqual(accounts[EMAIL], "Website User")

	def test_a_change_shows_the_field_names_and_not_the_values(self) -> None:
		user = frappe.get_doc("User", self.user.name)
		user.api_key, user.api_secret, user.first_name = "hidden-key", "hidden-secret", "Hidden"
		user.save(ignore_permissions=True, ignore_version=False)

		lines = [line for line in get_lines("Version") if line["attributes"]["docname"] == EMAIL]
		self.assertTrue(any("api_key" in line["attributes"]["data"] for line in lines))
		self.assertNotIn("hidden", json.dumps(lines).lower())

	def test_a_script_that_is_deleted_still_shows_without_its_code(self) -> None:
		script = frappe.get_doc(
			doctype="Server Script",
			name="datum-security-test",
			script_type="API",
			api_method="datum_security_test",
			script="frappe.response['message'] = 'hidden-code'",
		).insert()
		self.assertIn("datum-security-test", [x["attributes"]["record"] for x in get_lines("Server Script")])

		script.delete()
		lines = get_lines("Deleted Document")
		self.assertIn("datum-security-test", [line["attributes"]["deleted_name"] for line in lines])
		self.assertNotIn("hidden-code", json.dumps(lines))

	def test_an_export_that_frappe_writes_late_is_not_missed(self) -> None:
		publisher = LogPublisher("any", SOURCES["Access Log"])
		self.addCleanup(frappe.cache.delete_value, publisher.source.cursor_key)
		publisher.get_new_rows()

		log = frappe.get_doc(doctype="Access Log", user=self.user.name, export_from="User")
		log.flags.keep_user_and_timestamp = True
		log.creation = log.modified = now_datetime() - timedelta(minutes=15)
		log.insert(ignore_permissions=True)
		self.addCleanup(log.delete)
		self.assertNotIn(log.name, [row.name for row in publisher.get_new_rows()])

		later = now_datetime() + timedelta(minutes=6)
		with patch("central.integrations.datum.now_datetime", return_value=later):
			self.assertIn(log.name, [row.name for row in publisher.get_new_rows()])

	def test_a_datum_that_hangs_stops_the_run_and_a_refusal_does_not(self) -> None:
		for seconds, pushes in ((30, 1), (0, len(LOG_SOURCES))):
			# The first two readings are before the first push.
			clock = chain((0, 0), repeat(seconds))
			with (
				patch("central.integrations.datum.get_central_telemetry_region", return_value="any"),
				patch("central.integrations.datum.time.monotonic", side_effect=clock),
				patch.object(LogPublisher, "publish", return_value=None) as publish,
			):
				publish_logs()
			self.assertEqual(publish.call_count, pushes)

	def test_a_session_id_is_masked_in_every_source(self) -> None:
		sid = frappe.generate_hash()
		for source in LOG_SOURCES:
			row = frappe._dict(dict.fromkeys(source.fields, f"sid={sid}"), name=sid, creation=now_datetime())
			row.update({name: "{}" for name in ("data", "metadata") if name in row})
			row.pop("fingerprint", None)
			[line] = source.get_lines(source, [row])
			if source.doctype != "Error Log":
				self.assertNotIn(sid[:12], json.dumps(line["attributes"]), source.doctype)
			else:
				self.assertNotIn(sid[:12], line["attributes"]["traceback"])
