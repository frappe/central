"""The server-flow error envelope: known failures become clean, structured messages,
and no action ever reaches the user as a bare exception or raw traceback."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from central.errors import (
	ENVELOPE_KEY,
	ERROR_CATALOG,
	AtlasConnectionError,
	BillingActionRequired,
	ResourceActionError,
	build_envelope,
	handle_resource_operation,
	throw_action_error,
	to_error_response,
)


class TestErrorCatalog(IntegrationTestCase):
	def test_every_catalog_entry_is_complete(self):
		for code, entry in ERROR_CATALOG.items():
			for key in ("title", "message", "remediation", "retriable"):
				self.assertIn(key, entry, f"{code} missing {key}")

	def test_build_envelope_fills_context_and_keeps_shape(self):
		env = build_envelope("SERVER_NOT_FOUND", resource_id="vm-9")
		self.assertEqual(env["code"], "SERVER_NOT_FOUND")
		self.assertIn("vm-9", env["message"])
		self.assertFalse(env["retriable"])
		self.assertTrue(env["title"])

	def test_missing_placeholder_renders_empty_not_crash(self):
		env = build_envelope("SERVER_NOT_FOUND")
		self.assertEqual(env["code"], "SERVER_NOT_FOUND")

	def test_message_override_wins(self):
		env = build_envelope(
			"ATLAS_REJECTED", message="No capacity — retry shortly.", action="create this server"
		)
		self.assertEqual(env["message"], "No capacity — retry shortly.")
		self.assertEqual(env["title"], "This request couldn't be completed")

	def test_unknown_code_falls_back_to_unexpected(self):
		self.assertEqual(build_envelope("NOPE")["code"], "UNEXPECTED")

	def test_message_override_is_not_interpreted_as_a_format_template(self):
		message = 'Invalid value: {"image": "pilot"}'
		envelope = build_envelope("ATLAS_REJECTED", message=message)
		self.assertEqual(envelope["message"], message)


class TestThrowActionError(IntegrationTestCase):
	def setUp(self):
		frappe.clear_messages()

	def test_carries_envelope_on_the_message_log(self):
		with self.assertRaises(ResourceActionError) as caught:
			throw_action_error("SERVER_BUSY_RESIZING", action="start")
		self.assertEqual(caught.exception.envelope["code"], "SERVER_BUSY_RESIZING")
		self.assertEqual(frappe.message_log[-1][ENVELOPE_KEY]["code"], "SERVER_BUSY_RESIZING")

	def test_a_billing_failure_has_its_own_type(self):
		# The console offers a link to Billing by this type, as frappe-ui drops the envelope.
		for code in ("PAYMENT_METHOD_REQUIRED", "PAYMENT_OVERDUE"):
			with self.assertRaises(BillingActionRequired):
				throw_action_error(code)
		with self.assertRaises(ResourceActionError) as caught:
			throw_action_error("SERVER_BUSY_RESIZING", action="start")
		self.assertNotIsInstance(caught.exception, BillingActionRequired)

	def test_exc_override_keeps_the_status_type(self):
		with self.assertRaises(frappe.PermissionError):
			throw_action_error("PERMISSION_DENIED", exc=frappe.PermissionError, action="terminate")

	def test_surfaced_message_folds_in_the_remediation(self):
		# frappe-ui drops the structured envelope, so the "how to resolve" has to ride the
		# message the client actually reads.
		with self.assertRaises(frappe.PermissionError):
			throw_action_error("PERMISSION_DENIED", exc=frappe.PermissionError, action="terminate")
		surfaced = frappe.message_log[-1]["message"]
		self.assertIn("isn't allowed to terminate", surfaced)
		self.assertIn("Ask a team admin", surfaced)


class TestToErrorResponse(IntegrationTestCase):
	def test_preserves_a_user_facing_validation_message(self):
		env = to_error_response(frappe.ValidationError("Disk can't shrink below 40 GB."))
		self.assertEqual(env["code"], "VALIDATION_ERROR")
		self.assertIn("shrink", env["message"])

	def test_permission_maps_to_permission_denied(self):
		self.assertEqual(to_error_response(frappe.PermissionError("nope"))["code"], "PERMISSION_DENIED")

	def test_regional_diagnostic_is_hidden_from_customer(self):
		env = to_error_response(AtlasConnectionError("Set the Atlas region ID."))
		self.assertEqual(env["code"], "REGION_UNAVAILABLE")
		self.assertNotIn("Atlas", env["message"])
		self.assertNotIn("region ID", env["message"])

	def test_prebuilt_envelope_passes_through(self):
		error = ResourceActionError("x")
		error.envelope = {"code": "ATLAS_REJECTED"}
		self.assertEqual(to_error_response(error)["code"], "ATLAS_REJECTED")


class TestResourceOperationDecorator(IntegrationTestCase):
	def setUp(self):
		frappe.clear_messages()

	def test_unexpected_exception_becomes_a_clean_envelope(self):
		@handle_resource_operation
		def boom():
			raise KeyError("internal detail")

		with patch("central.errors.frappe.log_error") as log_error:
			with self.assertRaises(ResourceActionError) as caught:
				boom()
		log_error.assert_called_once()
		self.assertEqual(caught.exception.envelope["code"], "UNEXPECTED")
		# The raw exception text must never surface to the user.
		self.assertNotIn("internal detail", caught.exception.envelope["message"])

	def test_clean_validation_error_passes_through_enriched(self):
		@handle_resource_operation
		def bad():
			frappe.throw("Region is required.", frappe.ValidationError)

		with patch("central.errors.frappe.log_error") as log_error:
			with self.assertRaises(frappe.ValidationError) as caught:
				bad()
		log_error.assert_not_called()
		self.assertEqual(caught.exception.envelope["code"], "VALIDATION_ERROR")
		self.assertIn("Region is required", str(caught.exception))

	def test_prebuilt_error_is_not_reprocessed(self):
		@handle_resource_operation
		def rejected():
			throw_action_error("ATLAS_REJECTED", message="No capacity.", action="create this server")

		with self.assertRaises(ResourceActionError) as caught:
			rejected()
		self.assertEqual(caught.exception.envelope["message"], "No capacity.")
