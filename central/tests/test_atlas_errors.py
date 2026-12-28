import json
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase

from central.errors import (
	AtlasConnectionError,
	AtlasRejected,
	AtlasRequestUncertain,
	AtlasResourceGone,
	to_error_response,
)
from central.integrations.atlas import (
	MAXIMUM_METADATA_BYTES,
	MAXIMUM_METADATA_ENTRIES,
	MAXIMUM_METADATA_KEY_BYTES,
	AtlasClient,
)


class TestAtlasErrors(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.client = AtlasClient(Mock(), 0)

	def response(self, status, body):
		response = requests.Response()
		response.status_code = status
		response._content = json.dumps(body).encode()
		return response

	def test_mutation_server_error_is_uncertain_not_retriable(self):
		with self.assertRaises(AtlasRequestUncertain) as caught:
			self.client._read_response(self.response(503, {}), "POST")
		self.assertEqual(to_error_response(caught.exception)["code"], "OUTCOME_UNKNOWN")
		self.assertFalse(to_error_response(caught.exception)["retriable"])

	def test_successful_mutation_with_bad_receipt_is_uncertain(self):
		for body in ([], "not an object"):
			with self.subTest(body=body), self.assertRaises(AtlasRequestUncertain):
				self.client._read_response(self.response(201, body), "POST")
		response = self.response(201, {})
		response._content = b"not JSON"
		with self.assertRaises(AtlasRequestUncertain):
			self.client._read_response(response, "POST")

	def test_explicit_rejection_hides_regional_detail(self):
		with self.assertRaises(AtlasRejected) as caught:
			self.client._read_response(
				self.response(409, {"error": {"message": "No host has capacity."}}), "POST"
			)
		self.assertNotIn("host", to_error_response(caught.exception)["message"])

	def test_capacity_refusal_says_the_region_has_no_room(self):
		"""A capacity code from Atlas is a definite refusal, not an uncertain outcome, and
		tells the customer to pick a smaller size."""
		for status, code in (
			(503, "out_of_capacity"),
			(503, "affinity_unsatisfied"),
			(409, "insufficient_capacity"),
		):
			with self.subTest(code=code), self.assertRaises(AtlasRejected) as caught:
				self.client._read_response(
					self.response(status, {"error": {"code": code, "message": "No host has capacity."}}),
					"POST",
				)
			envelope = to_error_response(caught.exception)
			self.assertEqual(envelope["code"], "REGION_AT_CAPACITY")
			self.assertNotIn("host", envelope["message"])

	def test_unknown_capacity_says_the_region_is_temporarily_unavailable(self):
		"""Atlas cannot see its hosts, for example while it updates, so the region may have room."""
		with self.assertRaises(AtlasRejected) as caught:
			self.client._read_response(
				self.response(503, {"error": {"code": "capacity_unknown", "message": "No recent sample."}}),
				"POST",
			)
		envelope = to_error_response(caught.exception)
		self.assertEqual(envelope["code"], "REGION_UNAVAILABLE")
		self.assertTrue(envelope["retriable"])

	def test_other_refusal_stays_generic(self):
		with self.assertRaises(AtlasRejected) as caught:
			self.client._read_response(
				self.response(503, {"error": {"code": "placement_busy", "message": "Placement is busy."}}),
				"POST",
			)
		self.assertEqual(to_error_response(caught.exception)["code"], "ATLAS_REJECTED")

	def test_read_failure_does_not_claim_mutation_acceptance(self):
		with self.assertRaises(AtlasConnectionError) as caught:
			self.client._read_response(self.response(503, {}))
		self.assertNotIsInstance(caught.exception, AtlasRequestUncertain)

	def test_not_found_has_a_specific_outcome(self):
		with self.assertRaises(AtlasResourceGone):
			self.client._read_response(self.response(404, {"error": {"code": "not_found"}}))

	def test_a_not_found_that_atlas_did_not_write_never_means_gone(self):
		for method in ("GET", "DELETE"):
			with self.subTest(method=method), self.assertRaises(AtlasConnectionError) as caught:
				self.client._read_response(self.response(404, {}), method)
			self.assertNotIsInstance(caught.exception, AtlasResourceGone)

	def test_lost_mutation_reply_never_retries(self):
		with (
			patch.object(self.client, "_configuration", return_value=("https://atlas.example.test", 1)),
			patch("central.integrations.atlas.mint_atlas_token", return_value="test-token"),
			patch("central.integrations.atlas.requests.request", side_effect=requests.Timeout) as request,
		):
			with self.assertRaises(AtlasRequestUncertain):
				self.client.create_vm({"image_id": "pilot"})
		request.assert_called_once()

	def test_metadata_the_host_would_refuse_is_never_sent(self):
		"""Metal refuses a long key only after Atlas saved a draft machine, so Central stops it first."""
		oversized = {
			"too many entries": {f"key-{index}": "value" for index in range(MAXIMUM_METADATA_ENTRIES + 1)},
			"key too long": {"k" * (MAXIMUM_METADATA_KEY_BYTES + 1): "value"},
			"map too large": {"pilot-central": "v" * MAXIMUM_METADATA_BYTES},
		}
		for case, metadata in oversized.items():
			with (
				self.subTest(case=case),
				patch("central.integrations.atlas.requests.request") as request,
				self.assertRaises(frappe.ValidationError),
			):
				self.client.create_vm({"image_id": "pilot", "metadata": metadata})
			request.assert_not_called()

	def test_metadata_at_the_limits_is_sent(self):
		long_key = "k" * MAXIMUM_METADATA_KEY_BYTES
		metadata = {f"key-{index}": "value" for index in range(MAXIMUM_METADATA_ENTRIES - 1)} | {long_key: ""}
		metadata[long_key] = "v" * (MAXIMUM_METADATA_BYTES - len(json.dumps(metadata, separators=(",", ":"))))
		with (
			patch.object(self.client, "_configuration", return_value=("https://atlas.example.test", 1)),
			patch("central.integrations.atlas.mint_atlas_token", return_value="test-token"),
			patch(
				"central.integrations.atlas.requests.request", return_value=self.response(202, {})
			) as request,
		):
			self.client.create_vm({"image_id": "pilot", "metadata": metadata})
		request.assert_called_once()

	def test_metadata_replacement_sends_the_whole_map_to_the_server(self):
		metadata = {"central_action_id": "action-1", "pilot-central": "{}"}
		with (
			patch.object(self.client, "_configuration", return_value=("https://atlas.example.test", 1)),
			patch("central.integrations.atlas.mint_atlas_token", return_value="test-token"),
			patch(
				"central.integrations.atlas.requests.request", return_value=self.response(202, {})
			) as request,
		):
			self.client.replace_vm_metadata("vm-1", metadata)
		method, url = request.call_args.args
		self.assertEqual(
			(method, url), ("PUT", "https://atlas.example.test/api/atlas/virtual-machines/vm-1/metadata")
		)
		self.assertEqual(request.call_args.kwargs["json"], {"metadata": metadata})

	def test_console_opens_only_the_link_that_atlas_returns(self):
		"""The console has its own public address, so Central cannot build the link from the Atlas URL."""
		link = "https://atlas-console.example.test/#one-time"
		with patch.object(self.client, "_request", return_value={"token": "one-time", "console_url": link}):
			self.assertEqual(self.client.get_console_url("vm-1", mode="ssh"), link)

		for reply in ({"token": "one-time"}, {"console_url": "javascript:alert(1)"}):
			with (
				self.subTest(reply=reply),
				patch.object(self.client, "_request", return_value=reply),
				self.assertRaises(AtlasConnectionError),
			):
				self.client.get_console_url("vm-1", mode="ssh")

	def test_unknown_error_does_not_claim_nothing_changed(self):
		with patch("central.errors.frappe.log_error"):
			error = to_error_response(RuntimeError("private internal detail"))
		self.assertNotIn("nothing was changed", error["message"])
		self.assertNotIn("private", error["message"])
		self.assertFalse(error["retriable"])
