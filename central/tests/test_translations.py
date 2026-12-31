"""Copy a customer reads is translated when it is read, in the reader's language."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from central.api.servers import _validate_firewall_change
from central.errors import build_envelope
from central.infrastructure.doctype.resource_action.resource_action import get_error
from central.notification.extractor import extract
from central.utils.translations import get_inline_translations, get_translations_version
from central.www.dashboard import get_context as get_dashboard_context
from central.www.upgrading import get_context as get_upgrading_context

GERMAN = {
	"The {action} didn't complete": "{action} wurde nicht abgeschlossen",
	"resize": "Größenänderung",
}


@contextmanager
def reading_in_german():
	"""Read as a German user, with GERMAN as the whole translation catalog."""
	language = frappe.local.lang
	frappe.local.lang = "de"
	try:
		with patch("frappe.translate.get_all_translations", return_value=GERMAN):
			yield
	finally:
		frappe.local.lang = language


class TestErrorTranslation(IntegrationTestCase):
	def test_an_envelope_is_built_in_the_readers_language(self):
		with reading_in_german():
			envelope = build_envelope("ACTION_FAILED", action="resize")

		self.assertEqual(envelope["title"], "Größenänderung wurde nicht abgeschlossen")

	def test_an_action_keeps_only_copy_the_catalog_cannot_rebuild(self):
		action = frappe.new_doc("Resource Action")
		action.action, action.resource_id = "resize", "vm-1"

		catalog = action.get_custom_copy(build_envelope("ACTION_FAILED", action="resize"))
		region = action.get_custom_copy(build_envelope("ACTION_FAILED", message="The disk is full."))

		self.assertEqual(catalog, {"error_message": None, "remediation": None})
		self.assertEqual(region["error_message"], "The disk is full.")
		self.assertIsNone(region["remediation"])

	def test_a_stored_error_is_read_in_the_readers_language(self):
		row = frappe._dict(
			error_code="ACTION_FAILED",
			action="resize",
			resource_id="vm-1",
			error_message=None,
			remediation=None,
		)

		with reading_in_german():
			self.assertEqual(get_error(row)["title"], "Größenänderung wurde nicht abgeschlossen")


class TestTranslationCatalog(IntegrationTestCase):
	def test_the_notification_fixture_copy_reaches_the_catalog(self):
		fixture = Path(frappe.get_app_path("central", "fixtures", "notification_event_type.json"))
		with fixture.open("rb") as file:
			messages = {message for _line, _function, message, _comments in extract(file)}

		self.assertIn("Payment failed for invoice {{ reference_name }}", messages)
		self.assertIn("Payment for invoice {{ reference_name }} failed: {{ message }}", messages)


class TestFirewallErrors(IntegrationTestCase):
	def test_a_malformed_rule_names_the_field(self):
		change = {"inbound": [{"protocol": "nope", "ports": "", "cidrs": ["0.0.0.0/0"]}]}

		with self.assertRaisesRegex(frappe.ValidationError, "inbound.0.protocol"):
			_validate_firewall_change(change)


class TestTranslationCompatibility(IntegrationTestCase):
	def test_version_uses_frappe_api_when_available(self):
		with patch.object(frappe.translate, "get_translation_version", create=True, return_value="tv-42"):
			self.assertEqual(get_translations_version(), "tv-42")

	def test_version_falls_back_to_build_version_when_missing(self):
		with (
			patch.object(frappe.translate, "get_translation_version", create=True, new=None),
			patch("frappe.utils.get_build_version", return_value="build-123"),
		):
			self.assertEqual(get_translations_version(), "build-123")

	def test_inline_translations_are_skipped_when_endpoint_exists(self):
		with patch.object(frappe.translate, "get_boot_translations", create=True, return_value=GERMAN):
			self.assertIsNone(get_inline_translations())

	def test_inline_translations_skip_english_and_return_non_english_when_missing(self):
		original_lang = frappe.local.lang
		try:
			with patch.object(frappe.translate, "get_boot_translations", create=True, new=None):
				frappe.local.lang = "en"
				self.assertEqual(get_inline_translations(), {})

				frappe.local.lang = "de"
				with patch.object(frappe.translate, "get_messages_for_boot", return_value=GERMAN):
					self.assertEqual(get_inline_translations(), GERMAN)

				with (
					patch.object(frappe.translate, "get_messages_for_boot", new=None),
					patch("frappe.translate.get_all_translations", return_value=GERMAN) as mock_all,
				):
					self.assertEqual(get_inline_translations(), GERMAN)
					mock_all.assert_called_once_with("de")
		finally:
			frappe.local.lang = original_lang

	def test_dashboard_context_handles_missing_and_present_translation_apis(self):
		original_lang = frappe.local.lang
		try:
			frappe.local.lang = "de"
			with (
				patch("central.www.dashboard.get_csrf_token", return_value="csrf-token"),
				patch.object(frappe.translate, "get_translation_version", create=True, new=None),
				patch.object(frappe.translate, "get_boot_translations", create=True, new=None),
				patch("frappe.utils.get_build_version", return_value="build-123"),
				patch.object(frappe.translate, "get_messages_for_boot", return_value=GERMAN),
			):
				context = get_dashboard_context(frappe._dict(boot=frappe._dict()))
			self.assertEqual(context.boot["translations_version"], "build-123")
			self.assertEqual(context.boot["translations"], GERMAN)

			with (
				patch("central.www.dashboard.get_csrf_token", return_value="csrf-token"),
				patch.object(frappe.translate, "get_translation_version", create=True, return_value="tv-99"),
				patch.object(frappe.translate, "get_boot_translations", create=True, return_value=GERMAN),
			):
				context = get_dashboard_context(frappe._dict(boot=frappe._dict()))
			self.assertEqual(context.boot["translations_version"], "tv-99")
			self.assertNotIn("translations", context.boot)
		finally:
			frappe.local.lang = original_lang

	def test_upgrading_context_handles_missing_and_present_translation_apis(self):
		original_lang = frappe.local.lang
		try:
			frappe.local.lang = "de"
			with (
				patch.object(frappe.translate, "get_translation_version", create=True, new=None),
				patch.object(frappe.translate, "get_boot_translations", create=True, new=None),
				patch("frappe.utils.get_build_version", return_value="build-123"),
				patch.object(frappe.translate, "get_messages_for_boot", return_value=GERMAN),
			):
				context = frappe._dict()
				get_upgrading_context(context)
			self.assertEqual(context.translations_version, "build-123")
			self.assertEqual(frappe.parse_json(context.translations), GERMAN)

			with (
				patch.object(frappe.translate, "get_translation_version", create=True, return_value="tv-99"),
				patch.object(frappe.translate, "get_boot_translations", create=True, return_value=GERMAN),
			):
				context = frappe._dict()
				get_upgrading_context(context)
			self.assertEqual(context.translations_version, "tv-99")
			self.assertEqual(context.translations, "")
		finally:
			frappe.local.lang = original_lang
