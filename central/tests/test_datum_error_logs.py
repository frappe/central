import json
from datetime import datetime
from unittest.mock import patch

import frappe
import requests
from frappe.tests import IntegrationTestCase

from central.integrations.datum import (
	LOG_SOURCES,
	LogPublisher,
	get_central_datum_url,
	get_central_telemetry_region,
	get_machine_credential,
	to_log_line,
)
from central.tests.utils import ensure_region

ERROR_LOG = LOG_SOURCES[0]
CURSOR_KEY = ERROR_LOG.cursor_key
TRACEBACK = 'Traceback (most recent call last):\n  File "app.py", line 1\nValueError: bad plan\n'


class TestLogPublisher(IntegrationTestCase):
	def test_a_log_line_keeps_the_form_data_out(self) -> None:
		row = frappe._dict(
			name="error-1",
			creation=datetime(2026, 11, 14, 5, 0),
			method="central.billing.charge",
			error=TRACEBACK,
			fingerprint="f1",
			trace_id="",
			reference_doctype="Site",
			reference_name="site-1",
			metadata=json.dumps(
				{
					"type": "background_job",
					"job_name": "central.billing.charge",
					"form_dict": {"card": "secret"},
				}
			),
		)

		line = to_log_line(row)

		self.assertEqual(line["product"], "central")
		self.assertEqual(line["attributes"]["exception"], "ValueError")
		self.assertEqual(line["attributes"]["unhandled"], "1")
		self.assertEqual(line["attributes"]["reference_name"], "site-1")
		self.assertNotIn("secret", json.dumps(line))

	def test_new_error_logs_are_read_after_the_cursor(self) -> None:
		frappe.cache.delete_value(CURSOR_KEY)
		name = frappe.log_error("Central telemetry cursor test").name

		self.assertIn(name, [row.name for row in LogPublisher("any", ERROR_LOG).get_new_rows()])

	def test_nothing_is_sent_while_the_region_has_no_telemetry_host(self) -> None:
		frappe.log_error("Central telemetry test")
		with (
			patch("central.integrations.datum.get_telemetry_base_url", return_value=None),
			patch("central.integrations.datum.requests.post") as post,
		):
			LogPublisher("any", ERROR_LOG).publish()

		post.assert_not_called()

	def test_a_failed_first_push_keeps_the_first_cursor(self) -> None:
		frappe.cache.delete_value(CURSOR_KEY)
		self.addCleanup(frappe.cache.delete_value, CURSOR_KEY)
		frappe.log_error("Central telemetry first push test")
		with (
			patch(
				"central.integrations.datum.get_central_datum_url",
				return_value="https://telemetry-svc.datum.test",
			),
			patch("central.integrations.datum.region_id_of", return_value=1),
			patch("central.integrations.datum.mint_datum_token", return_value="token"),
			patch("central.integrations.datum.requests.post", side_effect=requests.ConnectionError("down")),
		):
			LogPublisher("any", ERROR_LOG).publish()
			first_cursor = frappe.cache.get_value(CURSOR_KEY)
			LogPublisher("any", ERROR_LOG).publish()

		self.assertTrue(first_cursor)
		self.assertEqual(frappe.cache.get_value(CURSOR_KEY), first_cursor)


class TestCentralTelemetryRegion(IntegrationTestCase):
	def test_central_sends_to_the_region_with_the_checkbox(self) -> None:
		region = frappe.get_doc("Region", ensure_region("telemetry-test-a"))
		region.is_central_telemetry_region = 1
		region.save(ignore_permissions=True)

		self.assertEqual(get_central_telemetry_region(), "telemetry-test-a")

	def test_only_one_region_takes_the_central_telemetry(self) -> None:
		first = frappe.get_doc("Region", ensure_region("telemetry-test-a"))
		first.is_central_telemetry_region = 1
		first.save(ignore_permissions=True)

		second = frappe.get_doc("Region", ensure_region("telemetry-test-b"))
		second.is_central_telemetry_region = 1
		with self.assertRaises(frappe.ValidationError):
			second.save(ignore_permissions=True)


class TestCentralDatumUrl(IntegrationTestCase):
	def test_central_sends_to_the_public_name_of_the_mesh_endpoint(self) -> None:
		region = frappe.get_doc("Region", ensure_region("telemetry-test-a"))
		region.db_set("proxy_domain", "par-9.example.com")
		with patch(
			"central.integrations.datum.get_telemetry_base_url",
			return_value="http://internal-telemetry-svc.par-9.example.com",
		):
			self.assertEqual(get_central_datum_url(region.name), "https://telemetry-svc.par-9.example.com")

	def test_central_sends_nothing_while_the_datum_is_not_available(self) -> None:
		region = frappe.get_doc("Region", ensure_region("telemetry-test-a"))
		region.db_set("proxy_domain", "par-9.example.com")
		with patch("central.integrations.datum.get_telemetry_base_url", return_value=None):
			self.assertIsNone(get_central_datum_url(region.name))


class TestMachineCredential(IntegrationTestCase):
	def test_the_machine_gets_a_token_for_its_own_resource(self) -> None:
		with (
			patch("central.integrations.datum.get_central_telemetry_region", return_value="region-a"),
			patch("central.integrations.datum.get_central_datum_url", return_value="https://datum.test"),
			patch("central.integrations.datum.region_id_of", return_value=1),
			patch("central.integrations.datum.mint_datum_token", return_value="token") as mint,
		):
			credential = get_machine_credential("central-machine")

		self.assertEqual(credential, {"endpoint": "https://datum.test", "token": "token"})
		mint.assert_called_once_with(1, "central-machine")

	def test_the_machine_cannot_use_the_resource_of_the_app(self) -> None:
		with self.assertRaises(ValueError):
			get_machine_credential("central")

	def test_no_available_datum_gives_no_token(self) -> None:
		with (
			patch("central.integrations.datum.get_central_telemetry_region", return_value=None),
			self.assertRaises(ValueError),
		):
			get_machine_credential("central-machine")
