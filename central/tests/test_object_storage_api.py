import json
from unittest.mock import Mock, patch
from urllib.parse import quote

import frappe
import requests
from frappe.tests import IntegrationTestCase

from central.integrations.object_storage import (
	ObjectStorageClient,
	ObjectStorageConnectionError,
	ObjectStorageDeleteTooLarge,
	ObjectStorageNotFound,
	ObjectStorageRejected,
	ObjectStorageRequestUncertain,
)
from central.services.api import storage as api
from central.services.doctype.deleted_bucket.deleted_bucket import DeletedBucket
from central.services.doctype.team_service.team_service import STORAGE_SERVICE, TeamService
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_region, oauth_request

CONTROLLER = "central.services.doctype.team_service.team_service"
ENDPOINT = "https://s3.example.test"


def receipt(name: str, access_key: str = "access") -> dict:
	return {"name": name, "credentials": {"access_key": access_key, "secret_access_key": "secret"}}


class ObjectStorageTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.suffix = frappe.generate_hash(length=6)
		self.region = ensure_region(f"storage-{self.suffix}")
		self.owner = ensure_user("storage.owner@example.test")
		self.viewer = ensure_user("storage.viewer@example.test")
		self.team = self._team("Storage", {self.viewer: "Viewer"})
		self.other_team = self._team("Other storage", {})

		self.cargo = Mock()
		self.cargo.create_bucket.side_effect = receipt
		self.cargo.rotate_credentials.side_effect = lambda name, access_key: receipt(name, "rotated")
		self.cargo.get_usage.return_value = {"usage": {"used_bytes": 2048, "object_count": 3}}
		self.client = self.enterContext(patch(f"{CONTROLLER}.ObjectStorageClient"))
		self.client.from_region.return_value = self.cargo
		self.subscribe = self.enterContext(
			patch(f"{CONTROLLER}.provision_service_subscription", return_value={"subscription": "sub-1"})
		)
		self.enterContext(patch(f"{CONTROLLER}.get_storage_plan", return_value="storage-plan"))
		self.enterContext(patch(f"{CONTROLLER}.get_storage_endpoint_url", return_value=ENDPOINT))
		self.end_subscription = self.enterContext(patch(f"{CONTROLLER}.end_subscription"))
		# The plan and subscription are billing fixtures this suite does not need.
		self.enterContext(patch.object(TeamService, "_validate_links"))
		self.enterContext(patch.object(DeletedBucket, "_validate_links"))

	def tearDown(self):
		frappe.set_user("Administrator")

	def _team(self, label: str, members: dict[str, str]) -> str:
		rows = [{"user": self.owner, "role": "Owner", "status": "Active"}]
		rows += [{"user": user, "role": role, "status": "Active"} for user, role in members.items()]
		team = {
			"doctype": "Team",
			"team_name": f"{label} {self.suffix}",
			"owner_user": self.owner,
			"members": rows,
		}
		return frappe.get_doc(team).insert().name

	def _create(self, team: str | None = None, bucket_name: str = "media") -> dict:
		# Bucket names are unique across every team and region, so each run takes its own.
		frappe.set_user(self.owner)
		return api.create_bucket(team or self.team, f"{bucket_name}-{self.suffix}", self.region)

	def _tenant_id(self, team: str) -> int:
		return frappe.db.get_value("Team", team, "tenant_id")


class TestTeamServiceLifecycle(ObjectStorageTestCase):
	def test_insert_creates_the_bucket_then_bills_it(self):
		bucket = self._create()

		self.cargo.create_bucket.assert_called_once_with(f"media-{self.suffix}")
		self.subscribe.assert_called_once_with(
			self.team, "storage-plan", cluster=self.region, changed_by=self.owner
		)
		service = frappe.get_doc("Team Service", bucket["name"])
		self.assertEqual(
			(service.status, service.subscription, service.endpoint_url), ("Active", "sub-1", ENDPOINT)
		)
		self.assertEqual(bucket["secret_access_key"], "secret")
		# Cargo signs Central's requests, so the secret is handed over once and never kept.
		self.assertFalse(frappe.db.exists("__Auth", {"doctype": "Team Service", "name": bucket["name"]}))

	def test_a_refused_bucket_bills_and_records_nothing(self):
		self.cargo.create_bucket.side_effect = ObjectStorageRejected("taken")

		with self.assertRaises(ObjectStorageRejected):
			self._create()

		self.subscribe.assert_not_called()
		self.assertFalse(frappe.db.exists("Team Service", {"team": self.team}))

	def test_an_unconfirmed_bucket_bills_and_records_nothing(self):
		self.cargo.create_bucket.side_effect = ObjectStorageRequestUncertain()

		with self.assertRaises(ObjectStorageRequestUncertain):
			self._create()

		self.subscribe.assert_not_called()
		self.assertFalse(frappe.db.exists("Team Service", {"team": self.team}))

	def test_a_region_without_an_endpoint_never_reaches_cargo(self):
		with (
			patch(f"{CONTROLLER}.get_storage_endpoint_url", side_effect=frappe.ValidationError("none")),
			self.assertRaises(frappe.ValidationError),
		):
			self._create()

		self.cargo.create_bucket.assert_not_called()

	def test_a_bucket_without_a_region_is_refused_before_cargo(self):
		service = frappe.get_doc(
			{
				"doctype": "Team Service",
				"team": self.team,
				"add_on_service": STORAGE_SERVICE,
				"bucket_name": "media",
			}
		)

		with self.assertRaisesRegex(frappe.MandatoryError, "A bucket needs a region."):
			service.insert(ignore_permissions=True)

		self.cargo.create_bucket.assert_not_called()

	def test_delete_removes_the_record_when_cargo_already_lost_the_bucket(self):
		bucket = self._create()
		self.cargo.delete_bucket.side_effect = ObjectStorageNotFound("gone")

		api.delete_bucket(self.team, bucket["name"])

		self.assertFalse(frappe.db.exists("Team Service", bucket["name"]))

	def test_deleting_the_last_bucket_ends_the_subscription(self):
		first = self._create(bucket_name="first")
		second = self._create(bucket_name="second")

		api.delete_bucket(self.team, first["name"])
		self.end_subscription.assert_not_called()

		api.delete_bucket(self.team, second["name"])
		self.end_subscription.assert_called_once_with("sub-1")


class TestObjectStorageApi(ObjectStorageTestCase):
	def test_lists_regions_and_only_the_teams_buckets_without_secrets(self):
		frappe.get_doc(
			{"doctype": "Service Detail", "region": self.region, "service": "storage", "status": "Available"}
		).insert(ignore_permissions=True)
		mine = self._create()
		self._create(self.other_team, "theirs")

		frappe.set_user(self.viewer)
		storage = api.get_object_storage(self.team)

		self.assertIn(self.region, [region.region for region in storage["regions"]])
		self.assertEqual([bucket.name for bucket in storage["buckets"]], [mine["name"]])
		self.assertNotIn("secret_access_key", storage["buckets"][0])

	def test_a_bucket_takes_the_name_as_given(self):
		frappe.set_user(self.owner)
		bucket = api.create_bucket(self.team, f" Media-{self.suffix} ", self.region)

		self.assertEqual(bucket["bucket_name"], f"media-{self.suffix}")

	def test_a_name_another_team_holds_in_any_region_is_refused(self):
		frappe.set_user(self.owner)
		api.create_bucket(
			self.other_team, f"media-{self.suffix}", ensure_region(f"storage-other-{self.suffix}")
		)

		with self.assertRaisesRegex(frappe.ValidationError, "already taken"):
			self._create()

	def test_a_name_in_the_server_bucket_shape_of_any_region_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "reserved"):
			self._create(bucket_name=f"{self._tenant_id(self.other_team)}-another-region-server-1")

		self.cargo.create_bucket.assert_not_called()

	def test_a_bucket_needs_a_name_and_a_region(self):
		frappe.set_user(self.owner)

		for bucket_name, region in (("  ", self.region), ("media", None)):
			with self.subTest(bucket_name=bucket_name, region=region):
				with self.assertRaisesRegex(frappe.ValidationError, "needs a name and a region"):
					api.create_bucket(self.team, bucket_name, region)

		self.cargo.create_bucket.assert_not_called()

	def test_usage_is_read_from_cargo(self):
		bucket = self._create()
		frappe.set_user(self.viewer)

		usage = api.get_bucket_usage(self.team, bucket["name"])

		self.assertEqual(usage, {"used_bytes": 2048, "object_count": 3})
		self.cargo.get_usage.assert_called_once_with(bucket["bucket_name"])

	def test_a_non_member_cannot_list_buckets(self):
		self._create(self.other_team, "theirs")
		frappe.set_user(self.viewer)

		with self.assertRaises(frappe.PermissionError):
			api.get_object_storage(self.other_team)

	def test_a_viewer_cannot_change_buckets(self):
		bucket = self._create()
		frappe.set_user(self.viewer)

		for call in (
			lambda: api.create_bucket(self.team, f"new-{self.suffix}", self.region),
			lambda: api.rotate_credentials(self.team, bucket["name"]),
			lambda: api.delete_bucket(self.team, bucket["name"]),
			lambda: api.set_bucket_quota(self.team, bucket["name"], 10, 0),
			lambda: api.set_bucket_allowed_origins(self.team, bucket["name"], ["https://shop.example.test"]),
		):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_cannot_reach_another_teams_bucket(self):
		other = self._create(self.other_team, "theirs")

		for call in (api.rotate_credentials, api.delete_bucket, api.get_bucket_usage):
			with self.subTest(call=call.__name__), self.assertRaises(frappe.DoesNotExistError):
				call(self.team, other["name"])

	def test_rotate_returns_the_new_key_once(self):
		bucket = self._create()

		rotated = api.rotate_credentials(self.team, bucket["name"])

		self.assertEqual((rotated["access_key"], rotated["secret_access_key"]), ("rotated", "secret"))
		self.assertEqual(frappe.db.get_value("Team Service", bucket["name"], "access_key"), "rotated")
		# Cargo replaces the key it is named, so Central names the one it holds.
		self.cargo.rotate_credentials.assert_called_once_with(bucket["bucket_name"], "access")

	def test_a_connected_app_gets_no_bucket_key(self):
		bucket = self._create()
		self.cargo.create_bucket.reset_mock()

		with oauth_request(self.owner):
			for call in (
				lambda: api.create_bucket(self.team, f"new-{self.suffix}", self.region),
				lambda: api.rotate_credentials(self.team, bucket["name"]),
			):
				with self.assertRaisesRegex(frappe.PermissionError, "connected app"):
					call()
		self.cargo.create_bucket.assert_not_called()
		self.cargo.rotate_credentials.assert_not_called()

	def test_an_operator_can_replace_bucket_keys_from_a_connected_app(self):
		"""Suspending a team replaces its keys and shows them to nobody."""
		bucket = self._create()

		with oauth_request("Administrator"):
			frappe.get_doc("Team Service", bucket["name"]).rotate_credentials()

		self.assertEqual(frappe.db.get_value("Team Service", bucket["name"], "access_key"), "rotated")

	def test_a_bucket_named_before_the_reservation_still_rotates(self):
		bucket = self._create()
		frappe.db.set_value("Team Service", bucket["name"], "bucket_name", f"7-par-1-server-{self.suffix}")

		rotated = api.rotate_credentials(self.team, bucket["name"])

		self.assertEqual(rotated["access_key"], "rotated")

	def test_a_team_behind_on_payment_adds_no_storage_but_may_lower_a_quota(self):
		bucket = self._create()
		self.cargo.get_usage.return_value = {"usage": {"quota_bytes": 50 * 1024**3, "quota_objects": 1000}}
		with (
			patch("central.billing.payments.settlement.is_behind_on_payment", return_value=True),
			patch(f"{api.__name__}.is_behind_on_payment", return_value=True),
		):
			for refused in (
				lambda: api.create_bucket(self.team, f"more-{self.suffix}", self.region),
				lambda: api.set_bucket_quota(self.team, bucket["name"], 60, 1000),
				lambda: api.set_bucket_quota(self.team, bucket["name"], 0, 1000),
				lambda: api.set_bucket_quota(self.team, bucket["name"], 50, 2000),
			):
				with self.assertRaises(frappe.ValidationError) as caught:
					refused()
				self.assertEqual(caught.exception.envelope["code"], "PAYMENT_OVERDUE")

			api.set_bucket_quota(self.team, bucket["name"], 40, 1000)

		self.cargo.create_bucket.assert_called_once()
		self.cargo.set_quota.assert_called_once_with(bucket["bucket_name"], 40, 1000)

	def test_quota_is_set_in_cargo(self):
		bucket = self._create()

		api.set_bucket_quota(self.team, bucket["name"], 50, 1000)

		self.cargo.set_quota.assert_called_once_with(bucket["bucket_name"], 50, 1000)


class TestBucketAllowedOrigins(ObjectStorageTestCase):
	"""These calls go through the real Cargo client, so only the HTTP request is faked."""

	def setUp(self):
		super().setUp()
		# Buckets are made through the mocked client; only the origin calls reach the real one.
		self.other = self._create(self.other_team, "other-media")
		self.bucket = self._create()
		region = Mock()
		region.name = self.region
		region.get_cargo_url.return_value = "https://cargo.example.test"
		region.get_atlas_region_id.return_value = 7
		self.client.from_region.return_value = ObjectStorageClient(region)
		self.enterContext(patch("central.integrations.object_storage.mint_cargo_token", return_value="token"))
		self.post = self.enterContext(patch("central.integrations.object_storage.requests.post"))

	def cargo_answers(self, status: int, body: dict) -> None:
		response = requests.Response()
		response.status_code = status
		response._content = json.dumps(body).encode()
		self.post.return_value = response

	def test_the_teams_list_reaches_cargo_for_its_bucket_and_region(self):
		stored = ["https://shop.example.test", "http://localhost:8000"]
		self.cargo_answers(
			200,
			{
				"message": {
					"name": self.bucket["bucket_name"],
					"region": self.region,
					"allowed_origins": stored,
				}
			},
		)

		answer = api.set_bucket_allowed_origins(
			self.team, self.bucket["name"], ["https://Shop.example.test/", "http://localhost:8000"]
		)

		self.assertEqual(answer, {"name": self.bucket["name"], "allowed_origins": stored})
		self.client.from_region.assert_called_with(self.region)
		url, body = self.post.call_args.args[0], self.post.call_args.kwargs["json"]
		self.assertTrue(url.endswith("cargo.object_storage.api.bucket.set_allowed_origins"))
		self.assertEqual(
			body,
			{
				"name": self.bucket["bucket_name"],
				"region": self.region,
				"origins": ["https://Shop.example.test/", "http://localhost:8000"],
			},
		)

	def test_a_viewer_reads_the_origins_cargo_holds(self):
		self.cargo_answers(
			200,
			{
				"message": {
					"name": self.bucket["bucket_name"],
					"region": self.region,
					"allowed_origins": ["https://shop.example.test"],
				}
			},
		)
		frappe.set_user(self.viewer)

		answer = api.get_bucket_allowed_origins(self.team, self.bucket["name"])

		self.assertEqual(answer["allowed_origins"], ["https://shop.example.test"])
		self.assertTrue(self.post.call_args.args[0].endswith("bucket.get_allowed_origins"))

	def test_cannot_set_origins_on_another_teams_bucket(self):
		with self.assertRaises(frappe.DoesNotExistError):
			api.set_bucket_allowed_origins(self.team, self.other["name"], ["https://shop.example.test"])

		self.post.assert_not_called()

	def test_cargos_refusal_reaches_the_caller_with_its_message(self):
		refusal = "This cluster runs Garage v2.1.0. Browser access to buckets needs Garage v2.3.0 or later."
		messages = json.dumps([json.dumps({"message": refusal})])
		self.cargo_answers(417, {"_server_messages": messages})

		frappe.clear_messages()
		with self.assertRaises(ObjectStorageRejected):
			api.set_bucket_allowed_origins(self.team, self.bucket["name"], ["https://shop.example.test"])

		# Frappe sends a caller the message log, not the exception's text.
		self.assertIn(refusal, [message.get("message") for message in frappe.message_log])


def s3_answer(body: str, status: int = 200) -> Mock:
	"""An S3 response, as Garage writes it."""
	content = f'<Result xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{body}</Result>'
	return Mock(status_code=status, headers={}, content=content.encode())


def contents(*keys: str) -> str:
	"""Objects as Garage lists them: Cargo's list URLs ask for percent-encoded keys."""
	return "<EncodingType>url</EncodingType>" + "".join(
		f"<Contents><Key>{quote(key)}</Key><Size>2048</Size><LastModified>2026-09-30T00:00:00.000Z</LastModified>"
		f'<ETag>"abc"</ETag></Contents>'
		for key in keys
	)


class BucketObjectsTestCase(ObjectStorageTestCase):
	def setUp(self):
		super().setUp()
		self.bucket = self._create()
		self.cargo.get_signed_url.side_effect = lambda name, endpoint, operation, params: (
			f"{endpoint}/{name}?{operation}"
		)
		client = self.enterContext(patch("central.integrations.object_storage.ObjectStorageClient"))
		client.from_region.return_value = self.cargo
		self.s3 = self.enterContext(patch("central.integrations.object_storage.requests.request"))
		self.s3.return_value = s3_answer("")

	def signed(self, operation: str) -> list[dict]:
		"""The parameters of each URL Central asked Cargo to sign for `operation`."""
		return [
			call.args[3] for call in self.cargo.get_signed_url.call_args_list if call.args[2] == operation
		]


class TestBucketObjects(BucketObjectsTestCase):
	def test_lists_one_page_of_objects_and_folders_through_a_signed_url(self):
		self.s3.return_value = s3_answer(
			contents("media/a.png")
			+ "<CommonPrefixes><Prefix>media%2Fthumbnails%2F</Prefix></CommonPrefixes>"
			+ "<NextContinuationToken>page-2</NextContinuationToken>"
		)
		frappe.set_user(self.viewer)

		page = api.list_objects(self.team, self.bucket["name"], prefix="media/", offset="page-1", limit=50)

		self.assertEqual(
			page,
			{
				"objects": [
					{
						"key": "media/a.png",
						"size_bytes": 2048,
						"last_modified": "2026-09-30T00:00:00+00:00",
						"etag": "abc",
					}
				],
				"folders": ["media/thumbnails/"],
				"next_offset": "page-2",
			},
		)
		self.assertEqual(
			self.signed("list_objects_v2"),
			[{"Prefix": "media/", "Delimiter": "/", "MaxKeys": 50, "ContinuationToken": "page-1"}],
		)
		name, endpoint = self.cargo.get_signed_url.call_args.args[:2]
		self.assertEqual((name, endpoint), (self.bucket["bucket_name"], ENDPOINT))
		self.assertEqual(
			self.s3.call_args.args, ("get", f"{ENDPOINT}/{self.bucket['bucket_name']}?list_objects_v2")
		)

	def test_the_last_page_has_no_offset(self):
		page = api.list_objects(self.team, self.bucket["name"])

		self.assertEqual(page, {"objects": [], "folders": [], "next_offset": None})
		self.assertNotIn("ContinuationToken", self.signed("list_objects_v2")[0])

	def test_page_size_is_capped_at_the_s3_maximum(self):
		for limit, expected in ((5000, 1000), (0, 1)):
			with self.subTest(limit=limit):
				api.list_objects(self.team, self.bucket["name"], limit=limit)
				self.assertEqual(self.signed("list_objects_v2")[-1]["MaxKeys"], expected)

	def test_download_url_is_signed_for_an_existing_object(self):
		self.s3.return_value = s3_answer(contents("media/a.png"))
		frappe.set_user(self.owner)

		result = api.get_download_url(self.team, self.bucket["name"], "media/a.png")

		self.assertEqual(result, {"url": f"{ENDPOINT}/{self.bucket['bucket_name']}?get_object"})
		self.assertEqual(self.signed("get_object"), [{"Key": "media/a.png"}])

	def test_a_viewer_cannot_download_an_object(self):
		frappe.set_user(self.viewer)

		with self.assertRaises(frappe.PermissionError):
			api.get_download_url(self.team, self.bucket["name"], "media/a.png")

		self.cargo.get_signed_url.assert_not_called()

	def test_a_missing_object_gets_no_download_url(self):
		# A listing from the key's prefix finds a longer key, not the key itself.
		self.s3.return_value = s3_answer(contents("gone.png.bak"))

		with self.assertRaises(ObjectStorageNotFound):
			api.get_download_url(self.team, self.bucket["name"], "gone.png")

		self.assertEqual(self.signed("get_object"), [])

	def test_s3_failures_map_to_object_storage_errors(self):
		cases = (
			(s3_answer("<Code>NoSuchBucket</Code>", 404), ObjectStorageNotFound),
			(s3_answer("<Code>AccessDenied</Code>", 403), ObjectStorageRejected),
			(Mock(status_code=200, headers={}, content=b"not xml"), ObjectStorageRejected),
			(requests.ConnectionError(), ObjectStorageConnectionError),
		)
		for answer, expected in cases:
			with self.subTest(expected=expected.__name__):
				if isinstance(answer, Exception):
					self.s3.side_effect, self.s3.return_value = answer, None
				else:
					self.s3.side_effect, self.s3.return_value = None, answer
				with self.assertRaises(expected):
					api.list_objects(self.team, self.bucket["name"])

	def test_cannot_read_another_teams_bucket(self):
		other = self._create(self.other_team, "theirs")
		frappe.set_user(self.owner)

		for call in (api.list_objects, lambda team, name: api.get_download_url(team, name, "a.png")):
			with self.assertRaises(frappe.DoesNotExistError):
				call(self.team, other["name"])

		self.cargo.get_signed_url.assert_not_called()

	def test_a_non_member_cannot_list_objects(self):
		frappe.set_user(self.viewer)

		with self.assertRaises(frappe.PermissionError):
			api.list_objects(self.other_team, self.bucket["name"])


class TestBucketObjectChanges(BucketObjectsTestCase):
	def test_upload_url_is_signed_for_the_key_and_content_type(self):
		frappe.set_user(self.owner)

		result = api.get_upload_url(self.team, self.bucket["name"], "media/a.png", "image/png")

		self.assertEqual(result, {"url": f"{ENDPOINT}/{self.bucket['bucket_name']}?put_object"})
		self.assertEqual(self.signed("put_object"), [{"Key": "media/a.png", "ContentType": "image/png"}])

	def test_invalid_keys_get_no_upload_url(self):
		for key in ("", "/a.png", "media/../a.png", "a" * 1025):
			with self.subTest(key=key[:20]), self.assertRaises(frappe.ValidationError):
				api.get_upload_url(self.team, self.bucket["name"], key, "image/png")

		self.cargo.get_signed_url.assert_not_called()

	def test_deletes_files_and_everything_under_a_folder_in_one_batch(self):
		self.s3.side_effect = [s3_answer(contents("logs/a.txt", "logs/old/b&c.txt")), s3_answer("")]
		frappe.set_user(self.owner)

		result = api.delete_objects(self.team, self.bucket["name"], keys=["db.sql"], prefixes=["logs/"])

		self.assertEqual(result, {"deleted": 3})
		self.assertEqual(self.signed("list_objects_v2"), [{"Prefix": "logs/", "MaxKeys": 1000}])
		method, url = self.s3.call_args.args
		self.assertEqual((method, url), ("post", f"{ENDPOINT}/{self.bucket['bucket_name']}?delete_objects"))
		self.assertEqual(
			self.s3.call_args.kwargs["data"].decode(),
			'<Delete xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Object><Key>db.sql</Key></Object>'
			"<Object><Key>logs/a.txt</Key></Object><Object><Key>logs/old/b&amp;c.txt</Key></Object>"
			"<Quiet>true</Quiet></Delete>",
		)

	def test_refuses_a_delete_over_the_limit_before_deleting_anything(self):
		full_page = contents(*(f"logs/{index}" for index in range(1000)))
		cases = (
			("a folder past one page", full_page + "<IsTruncated>true</IsTruncated>", []),
			("files and folders past the limit together", full_page, ["db.sql"]),
		)
		for label, page, keys in cases:
			with self.subTest(label), self.assertRaises(ObjectStorageDeleteTooLarge):
				self.s3.return_value = s3_answer(page)
				api.delete_objects(self.team, self.bucket["name"], keys=keys, prefixes=["logs/"])

		self.assertEqual(self.signed("delete_objects"), [])

	def test_a_partial_delete_is_reported(self):
		self.s3.return_value = s3_answer("<Error><Key>db.sql</Key><Code>AccessDenied</Code></Error>")

		with self.assertRaises(ObjectStorageRejected):
			api.delete_objects(self.team, self.bucket["name"], keys=["db.sql"])

	def test_refuses_the_whole_bucket_or_a_folder_without_a_slash(self):
		for prefixes in ([""], ["logs"]):
			with self.subTest(prefixes=prefixes), self.assertRaises(frappe.ValidationError):
				api.delete_objects(self.team, self.bucket["name"], prefixes=prefixes)

		self.cargo.get_signed_url.assert_not_called()

	def test_a_viewer_cannot_upload_or_delete(self):
		frappe.set_user(self.viewer)

		with self.assertRaises(frappe.PermissionError):
			api.get_upload_url(self.team, self.bucket["name"], "a.png", "image/png")
		with self.assertRaises(frappe.PermissionError):
			api.delete_objects(self.team, self.bucket["name"], keys=["a.png"])

		self.cargo.get_signed_url.assert_not_called()

	def test_cannot_change_another_teams_bucket(self):
		other = self._create(self.other_team, "theirs")
		frappe.set_user(self.owner)

		with self.assertRaises(frappe.DoesNotExistError):
			api.get_upload_url(self.team, other["name"], "a.png", "image/png")
		with self.assertRaises(frappe.DoesNotExistError):
			api.delete_objects(self.team, other["name"], keys=["a.png"])

		self.cargo.get_signed_url.assert_not_called()
