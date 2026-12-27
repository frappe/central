from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from central.identity.doctype.consent_log.consent_log import ConsentLog, ConsentSource
from central.tests.test_team_management import create_user
from central.tests.utils import set_policy_versions


class TestConsentLog(IntegrationTestCase):
	"""A consent record answers who accepted the notice, when, where, and which policy versions."""

	def setUp(self):
		set_policy_versions(self)
		self.email = create_user(f"consent.{frappe.generate_hash(length=8)}@example.test")
		self.email_group = frappe.get_doc(
			{"doctype": "Email Group", "title": f"Updates {frappe.generate_hash(length=6)}"}
		).insert()

	def test_a_record_keeps_the_versions_and_the_request(self):
		with patch.object(frappe.local, "request_ip", "203.0.113.5", create=True):
			log = ConsentLog.record(self.email, ConsentSource.EMAIL_CODE)

		self.assertEqual(
			(log.email, log.source, log.terms_version, log.privacy_version, log.ip_address),
			(self.email, "Email Code", "terms-v1", "privacy-v1", "203.0.113.5"),
		)
		self.assertIsNotNone(log.consented_at)

	def test_a_record_cannot_be_changed(self):
		log = ConsentLog.record(self.email, ConsentSource.EMAIL_CODE)
		log.terms_version = "terms-v2"

		with self.assertRaises(frappe.ValidationError):
			log.save()

	def test_the_user_joins_the_updates_group_once(self):
		self._use_updates_group(self.email_group.name)

		ConsentLog.record(self.email, ConsentSource.EMAIL_CODE)
		ConsentLog.record(self.email, ConsentSource.SIGN_IN)

		self.assertEqual(self._memberships(), 1)

	def test_no_group_or_a_global_opt_out_adds_nobody(self):
		self._use_updates_group(None)
		ConsentLog.record(self.email, ConsentSource.EMAIL_CODE)
		self.assertEqual(self._memberships(), 0)

		self._use_updates_group(self.email_group.name)
		frappe.get_doc({"doctype": "Email Unsubscribe", "email": self.email, "global_unsubscribe": 1}).insert(
			ignore_permissions=True
		)
		ConsentLog.record(self.email, ConsentSource.SIGN_IN)
		self.assertEqual(self._memberships(), 0)

	def _use_updates_group(self, email_group: str | None) -> None:
		previous = frappe.db.get_single_value("Central Settings", "updates_email_group")
		frappe.db.set_single_value("Central Settings", "updates_email_group", email_group)
		self.addCleanup(frappe.db.set_single_value, "Central Settings", "updates_email_group", previous)

	def _memberships(self) -> int:
		return frappe.db.count(
			"Email Group Member", {"email_group": self.email_group.name, "email": self.email}
		)
