import json
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils.password import set_encrypted_password

from central.errors import MailroomError
from central.infrastructure.doctype.user_mail_account.user_mail_account import (
	MailboxPoolEmpty,
	UserMailAccount,
	remove_mailbox,
)
from central.patches.v0_0.remove_suite_site_credentials import execute as remove_suite_site_credentials
from central.tests.test_iam import ensure_user

MAILBOX = "central.infrastructure.doctype.user_mail_account.user_mail_account"
FRAPPEMAIL_SERVICE = "central.infrastructure.doctype.frappemail_service.frappemail_service"
MAILROOM_URL = "https://mailroom.example.test"
DOMAIN = "notifications.example.test"


def response(status: int, body: dict | None = None) -> requests.Response:
	reply = requests.Response()
	reply.status_code = status
	reply._content = json.dumps(body).encode() if body else b""
	return reply


def refusal(status: int, error_type: str) -> requests.Response:
	return response(status, {"errors": [{"type": error_type, "message": "Refused."}]})


class TestServerMailbox(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		# Provisioning commits so a record outlives a failed call; tests roll back instead.
		self.enterContext(patch.object(frappe.db, "commit"))
		self.replies = {
			"ping": response(200, {"data": {"mail_hostname": "c1.example.test"}}),
			"get_domain": response(200, {"data": {"enabled": True, "is_verified": True}}),
			"create_account": response(201, {"data": {"email": "unused"}}),
			"create_app_password": response(201, {"data": {"id": "credential-1", "secret": "app-secret"}}),
			"delete_account": response(204),
		}
		self.request = self.enterContext(
			patch(
				"central.integrations.mailroom.requests.request",
				side_effect=lambda verb, url, **options: self.replies[url.rsplit(".", 1)[1]],
			)
		)
		self.service = self.new_service(smtp_server="smtp.example.test", minimum_available_mailboxes=3)
		self.region = frappe.get_doc(
			{
				"doctype": "Region",
				"region": frappe.generate_hash(length=8),
				"status": "Active",
				"frappemail_service": self.service.name,
			}
		).insert()

	def action(self, name: str = "action-1") -> Mock:
		action = Mock(region=self.region.name, team=None)
		action.name = name
		return action

	def statuses(self) -> list[str]:
		return frappe.get_all(
			"User Mail Account", filters={"frappemail_service": self.service.name}, pluck="status"
		)

	def test_refill_creates_only_the_missing_mailboxes(self):
		self.available_mailbox()

		self.service.refill()

		self.assertEqual(self.statuses(), ["Available"] * 3)

	def test_a_mailbox_has_no_password_and_central_keeps_its_app_password(self):
		mailbox = self.available_mailbox()

		create_account, create_app_password = self.request.call_args_list[-2:]
		self.assertEqual(
			create_account.args,
			("POST", f"{MAILROOM_URL}/api/v2/method/mailroom.api.mail.accounts.create_account"),
		)
		options = create_account.kwargs
		self.assertEqual(options["headers"]["Authorization"], "Tenant tenant-1:secret")
		self.assertFalse(options["allow_redirects"])
		self.assertEqual(options["json"]["email"], mailbox.email)
		self.assertNotIn("password", options["json"])
		self.assertIs(options["json"]["disable_receiving"], True)
		self.assertEqual(
			create_app_password.args,
			("POST", f"{MAILROOM_URL}/api/v2/method/mailroom.api.mail.accounts.create_app_password"),
		)
		self.assertEqual(
			create_app_password.kwargs["json"], {"email": mailbox.email, "description": "Frappe Cloud"}
		)
		self.assertEqual(mailbox.get_password(), "app-secret")
		self.assertEqual(frappe.db.get_value("User Mail Account", mailbox.name, "status"), "Available")

	def test_refill_creates_at_most_one_batch(self):
		with patch(f"{FRAPPEMAIL_SERVICE}.REFILL_BATCH_SIZE", 2):
			self.service.refill()

		self.assertEqual(self.statuses(), ["Available"] * 2)

	def test_a_failed_creation_stops_the_batch_and_stays_pending(self):
		failures = {
			"server error": response(500),
			"redirect": response(302),
			"refusal": refusal(422, "ValidationError"),
			"timeout": requests.Timeout(),
		}
		for number, (failure, reply) in enumerate(failures.items(), start=1):
			with self.subTest(failure), patch(f"{FRAPPEMAIL_SERVICE}.frappe.log_error"):
				self.request.side_effect = [reply]
				self.service.refill()

				self.assertEqual(self.statuses(), ["Pending"] * number)

	def test_a_service_without_credentials_gives_mailboxes_but_creates_none(self):
		mailbox = self.available_mailbox()
		self.service.db_set({"mailroom_url": None, "tenant_id": None})
		self.request.reset_mock()

		with patch(f"{FRAPPEMAIL_SERVICE}.frappe.log_error") as log_error:
			self.service.refill()

		log_error.assert_called_once()
		self.request.assert_not_called()
		self.assertEqual(self.statuses(), ["Available"])
		self.assertEqual(UserMailAccount.assign(self.action()).name, mailbox.name)

	def test_a_stale_pending_mailbox_is_removed_from_mailroom(self):
		for outcome, reply in {
			"deleted": response(204),
			"already gone": refusal(404, "DoesNotExistError"),
		}.items():
			with self.subTest(outcome):
				mailbox = self.pending_mailbox()
				self.replies["delete_account"] = reply
				self.request.reset_mock()

				UserMailAccount.clean_up_unfinished(self.service)

				self.assertEqual(mailbox.reload().status, "Deleted")
				deletion = self.request.call_args_list[0]
				self.assertEqual(deletion.args[0], "DELETE")
				self.assertEqual(deletion.kwargs["json"], {"email": mailbox.email})

	def test_another_tenants_mailbox_is_not_marked_deleted(self):
		"""Mailroom answers "not found" for another tenant's account, which can still send mail."""
		mailbox = self.pending_mailbox()
		self.replies["delete_account"] = refusal(404, "DoesNotExistError")
		self.replies["get_domain"] = refusal(404, "DoesNotExistError")

		with patch(f"{MAILBOX}.frappe.log_error") as log_error:
			UserMailAccount.clean_up_unfinished(self.service)

		log_error.assert_called_once()
		self.assertEqual(mailbox.reload().status, "Pending")

	def test_a_refused_deletion_keeps_the_mailbox_pending(self):
		mailbox = self.pending_mailbox()

		# A 404 that names no type comes from a proxy, not from Mailroom.
		for reply in (refusal(403, "TenantAddressError"), response(404)):
			with self.subTest(reply.status_code), patch(f"{MAILBOX}.frappe.log_error") as log_error:
				self.replies["delete_account"] = reply
				UserMailAccount.clean_up_unfinished(self.service)

				log_error.assert_called_once()
				self.assertEqual(mailbox.reload().status, "Pending")

	def test_a_server_takes_a_mailbox_and_a_retry_gets_the_same_one(self):
		first, second = self.available_mailbox(), self.available_mailbox()

		taken = UserMailAccount.assign(self.action())
		retried = UserMailAccount.assign(self.action())
		other = UserMailAccount.assign(self.action("action-2"))

		self.assertEqual(taken.name, first.name)
		self.assertEqual(retried.name, first.name)
		self.assertEqual(other.name, second.name)
		self.assertEqual(first.reload().status, "Assigned")

	def test_a_retry_after_a_failure_gets_a_new_mailbox(self):
		first, second = self.available_mailbox(), self.available_mailbox()
		UserMailAccount.assign(self.action())

		with patch(f"{MAILBOX}.frappe.enqueue"):
			UserMailAccount.queue_removal(resource_action="action-1", server=("is", "not set"))
		retried = UserMailAccount.assign(self.action())

		self.assertEqual(first.reload().status, "Removing")
		self.assertEqual(retried.name, second.name)

	def test_an_empty_pool_fails_the_creation(self):
		with self.assertRaises(MailboxPoolEmpty):
			UserMailAccount.assign(self.action())

	def test_a_region_without_a_frappemail_service_gets_no_mailbox(self):
		self.region.db_set("frappemail_service", None)

		self.assertIsNone(UserMailAccount.assign(self.action()))

	def test_a_disabled_frappemail_service_gives_no_mailbox(self):
		self.service.db_set("enabled", 0)
		self.available_mailbox()

		self.assertIsNone(UserMailAccount.assign(self.action()))

	def test_sites_send_through_the_mailbox_over_starttls(self):
		mailbox = self.available_mailbox()

		config = mailbox.get_site_config()

		self.assertEqual(config["mail_server"], "smtp.example.test")
		self.assertEqual((config["mail_port"], config["use_tls"], config["use_ssl"]), (587, 1, 0))
		self.assertEqual((config["mail_login"], config["auto_email_id"]), (mailbox.email, mailbox.email))
		self.assertEqual(config["mail_password"], mailbox.get_password())

	def test_sites_send_over_ssl_on_port_465(self):
		self.service.db_set("smtp_port", 465)

		config = self.available_mailbox().get_site_config()

		self.assertEqual((config["mail_port"], config["use_tls"], config["use_ssl"]), (465, 0, 1))

	def test_a_new_service_takes_the_mail_server_of_its_tenant(self):
		service = self.new_service()

		self.assertEqual((service.smtp_server, service.smtp_port), ("c1.example.test", 587))

	def test_a_new_service_fails_when_its_tenant_has_no_mail_server(self):
		self.replies["ping"] = response(200, {"data": {"mail_hostname": None}})

		with self.assertRaisesRegex(frappe.ValidationError, "no mail server"):
			self.new_service()

	def test_a_changed_connection_needs_an_active_domain_of_the_tenant(self):
		inactive = {"disabled": (False, True), "unverified": (True, False)}
		for state, (enabled, is_verified) in inactive.items():
			with self.subTest(state), self.assertRaisesRegex(frappe.ValidationError, "not active"):
				self.replies["get_domain"] = response(
					200, {"data": {"enabled": enabled, "is_verified": is_verified}}
				)
				self.new_service()

		self.replies["get_domain"] = refusal(404, "DoesNotExistError")
		for field in ("mailroom_url", "tenant_id", "tenant_secret", "domain"):
			with self.subTest(field), self.assertRaises(MailroomError):
				service = frappe.get_doc("FrappeMail Service", self.service.name)
				service.set(field, "https://other.example.test" if field == "mailroom_url" else "other")
				service.save()

	def test_an_unrelated_change_does_not_call_mailroom(self):
		self.request.reset_mock()
		service = frappe.get_doc("FrappeMail Service", self.service.name)
		service.enabled = 0

		service.save()

		self.request.assert_not_called()

	def test_an_unsupported_smtp_port_is_refused(self):
		self.service.smtp_port = 2525

		with self.assertRaisesRegex(frappe.ValidationError, "465 .* or 587"):
			self.service.save()

	def test_a_terminated_server_queues_its_mailbox_removal(self):
		self.available_mailbox()
		UserMailAccount.assign(self.action())
		UserMailAccount.link_server("action-1", "server-1")

		with patch(f"{MAILBOX}.frappe.enqueue") as enqueue:
			UserMailAccount.queue_removal(server="server-1")

		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])
		self.assertEqual(self.statuses(), ["Removing"])

	def test_an_operator_can_remove_an_available_mailbox(self):
		mailbox = self.available_mailbox()

		with patch(f"{MAILBOX}.frappe.enqueue") as enqueue:
			mailbox.revoke()

		enqueue.assert_called_once()
		self.assertEqual(mailbox.reload().status, "Removing")

	def test_a_mail_operator_edits_the_pool_but_not_the_connection(self):
		self.become_mail_operator()
		for ptype in ("create", "delete"):
			self.assertFalse(frappe.has_permission("FrappeMail Service", ptype), ptype)
		service = frappe.get_doc("FrappeMail Service", self.service.name)
		service.update(
			{
				"minimum_available_mailboxes": 5,
				"mailroom_url": "https://other.example.test",
				"smtp_server": "other.example.test",
			}
		)

		service.save()

		saved = frappe.get_doc("FrappeMail Service", self.service.name)
		self.assertEqual(saved.minimum_available_mailboxes, 5)
		self.assertEqual((saved.mailroom_url, saved.smtp_server), (MAILROOM_URL, "smtp.example.test"))
		self.assertEqual(saved.get_password("tenant_secret"), "secret")

	def test_a_refresh_sends_the_tenant_secret_only_to_the_saved_address(self):
		self.become_mail_operator()
		self.request.reset_mock()
		service = frappe.get_doc("FrappeMail Service", self.service.name)
		service.mailroom_url = "https://other.example.test"

		service.refresh_smtp_server()

		self.request.assert_called_once()
		self.assertTrue(self.request.call_args.args[1].startswith(MAILROOM_URL))
		self.assertEqual(
			frappe.db.get_value("FrappeMail Service", self.service.name, "smtp_server"), "c1.example.test"
		)

	def test_only_mail_staff_remove_a_mailbox(self):
		mailbox = self.available_mailbox()
		frappe.set_user(ensure_user("mailbox.customer@example.test"))
		with self.assertRaises(frappe.PermissionError):
			mailbox.revoke()

		self.become_mail_operator()
		self.assertFalse(frappe.has_permission("User Mail Account", "write", mailbox.name))
		with patch(f"{MAILBOX}.frappe.enqueue") as enqueue:
			mailbox.revoke()
		enqueue.assert_called_once()

	def become_mail_operator(self) -> None:
		frappe.set_user("Administrator")
		operator = ensure_user("mailbox.operator@example.test")
		frappe.get_doc("User", operator).add_roles("Mail Operator")
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(operator)

	def test_a_mailbox_is_deleted_only_after_its_removal(self):
		mailbox = self.available_mailbox()

		with self.assertRaises(frappe.ValidationError):
			mailbox.delete()

		mailbox.db_set("status", "Deleted")
		mailbox.delete()

		self.assertFalse(frappe.db.exists("User Mail Account", mailbox.name))

	def test_a_removal_job_skips_a_mailbox_no_longer_queued_for_removal(self):
		mailbox = self.available_mailbox()
		self.request.reset_mock()

		remove_mailbox(mailbox.name)

		self.request.assert_not_called()
		self.assertEqual(mailbox.reload().status, "Available")

	def test_a_disabled_service_still_retries_a_failed_removal_but_creates_none(self):
		mailbox = self.stale(self.available_mailbox())
		mailbox.db_set("status", "Removing", update_modified=False)
		self.service.db_set("enabled", 0)
		self.request.reset_mock()

		self.service.refill()

		self.assertEqual(mailbox.reload().status, "Deleted")
		self.request.assert_called_once()

	def test_the_patch_deletes_only_the_suite_site_secret(self):
		set_encrypted_password("FrappeMail Service", self.service.name, "old", "api_secret")

		# DDL would commit the test's records.
		with patch.object(frappe.db, "sql_ddl"):
			remove_suite_site_credentials()

		service = frappe.get_doc("FrappeMail Service", self.service.name)
		self.assertIsNone(service.get_password("api_secret", raise_exception=False))
		self.assertEqual(service.get_password("tenant_secret"), "secret")

	def new_service(self, **values):
		return frappe.get_doc(
			{
				"doctype": "FrappeMail Service",
				"service_name": frappe.generate_hash(length=8),
				"domain": DOMAIN,
				"mailroom_url": MAILROOM_URL,
				"tenant_id": "tenant-1",
				"tenant_secret": "secret",
				**values,
			}
		).insert()

	def available_mailbox(self) -> UserMailAccount:
		return UserMailAccount.provision(self.service)

	def pending_mailbox(self) -> UserMailAccount:
		mailbox = frappe.get_doc(
			{
				"doctype": "User Mail Account",
				"email": f"notifications-{frappe.generate_hash(length=6)}@{DOMAIN}",
				"frappemail_service": self.service.name,
				"password": "password",
			}
		).insert()
		return self.stale(mailbox)

	def stale(self, mailbox: UserMailAccount) -> UserMailAccount:
		mailbox.db_set("modified", "2026-01-01 00:00:00", update_modified=False)
		return mailbox
