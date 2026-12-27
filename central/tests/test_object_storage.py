import json
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
import requests

from central.integrations.object_storage import (
	BucketInteractions,
	ObjectStorageClient,
	ObjectStorageConnectionError,
	ObjectStorageNotFound,
	ObjectStorageRejected,
	ObjectStorageRequestUncertain,
)


class TestObjectStorageClient(TestCase):
	def response(self, status: int, body) -> requests.Response:
		response = requests.Response()
		response.status_code = status
		response._content = json.dumps(body).encode()
		return response

	def region(self) -> Mock:
		region = Mock()
		region.get_cargo_url.return_value = "https://cargo.par-2.example.test"
		region.name = "par-2"
		region.get_atlas_region_id.return_value = 7
		return region

	def client(self) -> ObjectStorageClient:
		return ObjectStorageClient(self.region())

	def test_the_access_key_is_read_from_a_url_that_cargo_signs(self):
		signed = "https://s3.example.test/b?X-Amz-Credential=GK-1%2F20261225%2Fpar-2%2Fs3%2Faws4_request"
		with patch.object(ObjectStorageClient, "get_signed_url", return_value=signed) as get_signed_url:
			self.assertEqual(self.client().get_access_key("b", "https://s3.example.test"), "GK-1")
			get_signed_url.assert_called_once_with("b", "https://s3.example.test", "list_objects_v2")

			get_signed_url.return_value = "https://s3.example.test/b"
			with self.assertRaises(ObjectStorageRequestUncertain):
				self.client().get_access_key("b", "https://s3.example.test")

	def test_create_bucket_uses_the_cargo_method_contract(self):
		response = Mock(status_code=200)
		response.json.return_value = {
			"message": {
				"name": "pilot-action-1",
				"region": "par-2",
				"credentials": {"access_key": "access", "secret_access_key": "secret"},
			}
		}

		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.requests.post", return_value=response) as post,
		):
			result = self.client().create_bucket("pilot-action-1")

		self.assertEqual(
			result,
			{
				"name": "pilot-action-1",
				"region": "par-2",
				"credentials": {"access_key": "access", "secret_access_key": "secret"},
			},
		)
		post.assert_called_once_with(
			"https://cargo.par-2.example.test/api/method/cargo.object_storage.api.bucket.create_bucket",
			json={"name": "pilot-action-1", "region": "par-2", "tags": {}},
			headers={"X-Cargo-Access-Token": "cargo-token"},
			timeout=(5, 20),
			allow_redirects=False,
		)

	def test_bucket_operations_use_the_named_cargo_methods(self):
		for operation, method, arguments in (
			("delete_bucket", "delete_bucket", {}),
			("rotate_credentials", "rotate_credentials", {"access_key": "old-access"}),
			("set_allowed_origins", "set_allowed_origins", {"origins": ["https://erp.example.test"]}),
		):
			with self.subTest(operation=operation):
				response = Mock(status_code=200)
				message = {"name": "pilot-action-1", "region": "par-2"}
				if operation == "rotate_credentials":
					message["credentials"] = {"access_key": "access", "secret_access_key": "secret"}
				if operation == "set_allowed_origins":
					message["allowed_origins"] = ["https://erp.example.test"]
				response.json.return_value = {"message": message}
				with (
					patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
					patch("central.integrations.object_storage.requests.post", return_value=response) as post,
				):
					result = getattr(self.client(), operation)("pilot-action-1", **arguments)

				self.assertEqual(result, message)
				self.assertEqual(
					post.call_args.args[0],
					f"https://cargo.par-2.example.test/api/method/cargo.object_storage.api.bucket.{method}",
				)
				self.assertEqual(
					post.call_args.kwargs["json"], {"name": "pilot-action-1", "region": "par-2", **arguments}
				)

	def test_a_signed_url_must_be_at_the_bucket_endpoint(self):
		endpoint = "https://s3-svc.par-2.example.test"
		for url, is_accepted in (
			(f"{endpoint}/bucket?X-Amz-Signature=1", True),
			("http://s3-svc.par-2.example.test/bucket", False),
			("https://s3-svc.par-2.example.test@10.0.0.5/bucket", False),
			("http://10.0.0.5/bucket", False),
		):
			message = {"name": "bucket", "region": "par-2", "url": url}
			with (
				self.subTest(url=url),
				patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
				patch(
					"central.integrations.object_storage.requests.post",
					return_value=self.response(200, {"message": message}),
				),
			):
				if is_accepted:
					self.assertEqual(self.client().get_signed_url("bucket", endpoint, "get_object"), url)
				else:
					with self.assertRaises(ObjectStorageRequestUncertain):
						self.client().get_signed_url("bucket", endpoint, "get_object")

	def test_from_region_reads_the_cargo_url_of_a_region_with_available_storage(self):
		with (
			patch("central.integrations.object_storage.frappe.db.exists", return_value=True) as exists,
			patch(
				"central.integrations.object_storage.frappe.get_doc", return_value=self.region()
			) as get_doc,
		):
			client = ObjectStorageClient.from_region("par-2")

		get_doc.assert_called_once_with("Region", "par-2")
		exists.assert_called_once_with(
			"Service Detail",
			{"service": "storage", "region": "par-2", "status": "Available"},
			cache=False,
		)
		self.assertEqual(client.cargo_endpoint, "https://cargo.par-2.example.test")
		self.assertEqual(client.region, "par-2")
		self.assertEqual(client.region_id, 7)

	def test_from_region_requires_available_storage(self):
		with (
			patch("central.integrations.object_storage.frappe.db.exists", return_value=False),
			patch("central.integrations.object_storage.frappe.get_doc", return_value=self.region()),
			self.assertRaisesRegex(frappe.ValidationError, "No available storage service"),
		):
			ObjectStorageClient.from_region("par-2")

	def test_lost_reply_is_uncertain_and_is_not_retried(self):
		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.requests.post", side_effect=requests.Timeout) as post,
			self.assertRaises(ObjectStorageRequestUncertain) as caught,
		):
			self.client().create_bucket("pilot-action-1")

		self.assertEqual(
			str(caught.exception),
			"Could not confirm the object storage operation. Do not retry automatically.",
		)
		self.assertEqual(post.call_count, 1)

	def test_server_error_is_an_uncertain_mutation(self):
		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.frappe.logger") as logger,
			patch(
				"central.integrations.object_storage.requests.post",
				return_value=self.response(503, {"exception": "unavailable"}),
			),
			self.assertRaises(ObjectStorageRequestUncertain) as caught,
		):
			self.client().create_bucket("pilot-action-1")

		self.assertEqual(
			str(caught.exception),
			"Could not confirm the object storage operation. Do not retry automatically.",
		)
		logger.return_value.warning.assert_called_once_with(
			"Cargo object-storage request returned HTTP %s.", 503
		)

	def test_explicit_client_error_is_a_rejection(self):
		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.frappe.logger") as logger,
			patch(
				"central.integrations.object_storage.requests.post",
				return_value=self.response(409, {"exception": "bucket exists"}),
			),
			self.assertRaises(ObjectStorageRejected) as caught,
		):
			self.client().create_bucket("pilot-action-1")

		self.assertEqual(str(caught.exception), "Object storage request was rejected.")
		logger.return_value.warning.assert_called_once_with(
			"Cargo object-storage request returned HTTP %s.", 409
		)

	def test_set_quota_sends_the_caps(self):
		response = self.response(200, {"message": {"name": "b", "region": "par-2", "size_gib": 50}})

		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.requests.post", return_value=response) as post,
		):
			self.client().set_quota("b", 50, 1000)

		self.assertEqual(
			post.call_args.kwargs["json"],
			{"name": "b", "region": "par-2", "size_gib": 50, "max_objects": 1000},
		)

	def test_a_validation_refusal_carries_cargos_message(self):
		messages = json.dumps([json.dumps({"message": "The bucket name 42-par-2-media is already taken."})])

		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.frappe.logger"),
			patch(
				"central.integrations.object_storage.requests.post",
				return_value=self.response(417, {"_server_messages": messages}),
			),
			self.assertRaises(ObjectStorageRejected) as caught,
		):
			self.client().create_bucket("42-par-2-media")

		self.assertEqual(str(caught.exception), "The bucket name 42-par-2-media is already taken.")

	def test_a_validation_refusal_without_a_message_stays_generic(self):
		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.frappe.logger"),
			patch(
				"central.integrations.object_storage.requests.post",
				return_value=self.response(417, {"exception": "refused"}),
			),
			self.assertRaises(ObjectStorageRejected) as caught,
		):
			self.client().create_bucket("42-par-2-media")

		self.assertEqual(str(caught.exception), "Object storage request was rejected.")

	def test_usage_needs_a_usage_receipt(self):
		for message, expected in (
			({"name": "b", "region": "par-2", "usage": {"used_bytes": 1}}, {"used_bytes": 1}),
			({"name": "b", "region": "par-2"}, None),
		):
			with self.subTest(message=message):
				with (
					patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
					patch(
						"central.integrations.object_storage.requests.post",
						return_value=self.response(200, {"message": message}),
					),
				):
					if expected is None:
						with self.assertRaises(ObjectStorageRequestUncertain):
							self.client().get_usage("b")
					else:
						self.assertEqual(self.client().get_usage("b")["usage"], expected)

	def test_a_missing_bucket_is_reported_as_such(self):
		with (
			patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
			patch("central.integrations.object_storage.frappe.logger"),
			patch(
				"central.integrations.object_storage.requests.post",
				return_value=self.response(404, {"exception": "no such bucket"}),
			),
			self.assertRaises(ObjectStorageNotFound) as caught,
		):
			self.client().rotate_credentials("pilot-action-1", "old-access")

		self.assertEqual(str(caught.exception), "The bucket does not exist.")

	def test_malformed_success_receipt_is_uncertain(self):
		for body in ({}, {"message": []}):
			with self.subTest(body=body):
				with (
					patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
					patch(
						"central.integrations.object_storage.requests.post",
						return_value=self.response(200, body),
					),
					self.assertRaises(ObjectStorageRequestUncertain),
				):
					self.client().create_bucket("pilot-action-1")

	def test_receipt_must_match_the_requested_bucket_and_region(self):
		for message in (
			{"name": "another-bucket", "region": "par-2", "credentials": self.credentials()},
			{"name": "pilot-action-1", "region": "another-region", "credentials": self.credentials()},
		):
			with self.subTest(message=message):
				with (
					patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
					patch(
						"central.integrations.object_storage.requests.post",
						return_value=self.response(200, {"message": message}),
					),
					self.assertRaises(ObjectStorageRequestUncertain),
				):
					self.client().create_bucket("pilot-action-1")

	def test_credential_receipts_require_non_empty_keys(self):
		for credentials in ({}, {"access_key": "access"}, {"access_key": "", "secret_access_key": "secret"}):
			with self.subTest(credentials=credentials):
				message = {"name": "pilot-action-1", "region": "par-2", "credentials": credentials}
				with (
					patch("central.integrations.object_storage.mint_cargo_token", return_value="cargo-token"),
					patch(
						"central.integrations.object_storage.requests.post",
						return_value=self.response(200, {"message": message}),
					),
					self.assertRaises(ObjectStorageRequestUncertain),
				):
					self.client().rotate_credentials("pilot-action-1", "old-access")

	@staticmethod
	def credentials() -> dict:
		return {"access_key": "access", "secret_access_key": "secret"}


class TestOpenObject(TestCase):
	KEY = "sites/site/backups/20261201/120000/files.tar"

	def setUp(self):
		with patch.object(ObjectStorageClient, "from_region"):
			self.bucket = BucketInteractions("par-2", "bucket", "https://s3.example.test")
		self.enterContext(
			patch.object(
				BucketInteractions, "get_download_url", return_value="https://s3.example.test/signed"
			)
		)
		self.send = self.enterContext(patch("central.integrations.object_storage.send_limited_request"))

	def test_a_file_opens_as_a_stream_or_is_read_within_a_limit(self):
		self.send.return_value = Mock(status_code=206)
		resume = {"Range": "bytes=10-"}

		self.assertIs(self.bucket.open_object(self.KEY, resume), self.send.return_value)
		self.assertEqual(self.send.call_args.args, ("GET", "https://s3.example.test/signed"))
		self.assertEqual(self.send.call_args.kwargs["headers"], resume)
		self.assertIsNone(self.send.call_args.kwargs["maximum_bytes"])

		self.bucket.open_object(self.KEY, maximum_bytes=5)
		self.assertEqual(self.send.call_args.kwargs["maximum_bytes"], 5)

	def test_a_refused_file_closes_its_connection(self):
		for status, error in ((404, ObjectStorageNotFound), (403, ObjectStorageRejected)):
			self.send.return_value = Mock(status_code=status)
			with self.assertRaises(error):
				self.bucket.open_object(self.KEY)
			self.send.return_value.close.assert_called_once()

		self.send.side_effect = requests.ConnectionError
		with self.assertRaises(ObjectStorageConnectionError):
			self.bucket.open_object(self.KEY)

	def test_a_name_that_leaves_its_folder_is_refused_before_a_request(self):
		with self.assertRaises(frappe.ValidationError):
			self.bucket.open_object("sites/site/backups/../../other")
		self.send.assert_not_called()
