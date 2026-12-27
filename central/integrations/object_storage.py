from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import frappe
import requests
from botocore.handlers import decode_list_object_v2
from botocore.model import ServiceModel
from botocore.parsers import ResponseParserError, create_parser
from botocore.serialize import create_serializer
from botocore.session import get_session
from frappe import _

from central.integrations.cargo import TOKEN_HEADER
from central.integrations.limited_request import send_limited_request
from central.sso import mint_cargo_token

if TYPE_CHECKING:
	from central.infrastructure.doctype.region.region import Region


class ObjectStorageConnectionError(frappe.ValidationError):
	"""Cargo could not confirm an object-storage operation."""


class ObjectStorageRejected(ObjectStorageConnectionError):
	"""Cargo explicitly rejected an object-storage operation."""


class ObjectStorageNotFound(ObjectStorageRejected):
	"""Cargo says the bucket does not exist."""


class ObjectStorageDeleteTooLarge(frappe.ValidationError):
	"""A delete covers more objects than one request may remove."""


class ObjectStorageRequestUncertain(ObjectStorageConnectionError):
	"""Cargo may have completed a mutation without returning a usable receipt."""

	def __init__(self, *args):
		super().__init__(
			*(args or (_("Could not confirm the object storage operation. Do not retry automatically."),))
		)


class ObjectStorageClient:
	"""Call one region's Cargo bucket-control API."""

	def __init__(self, region: Region):
		self.cargo_endpoint = region.get_cargo_url()
		self.region = region.name
		self.region_id = region.get_atlas_region_id()

	@classmethod
	def from_region(cls, region: str | Region) -> ObjectStorageClient:
		region = frappe.get_doc("Region", region) if isinstance(region, str) else region
		if not frappe.db.exists(
			"Service Detail",
			{"service": "storage", "region": region.name, "status": "Available"},
			cache=False,
		):
			frappe.throw(
				_("No available storage service in region {0}.").format(region.name), frappe.ValidationError
			)

		return cls(region)

	def _call(self, method: str, name: str, **arguments) -> dict:
		try:
			response = requests.post(
				f"{self.cargo_endpoint}/api/method/cargo.object_storage.api.bucket.{method}",
				json={"name": name, "region": self.region, **arguments},
				headers={TOKEN_HEADER: mint_cargo_token(self.region_id)},
				timeout=(5, 20),
				allow_redirects=False,
			)
		except requests.RequestException as error:
			raise ObjectStorageRequestUncertain() from error

		result = self._read_response(response)
		self._validate_receipt(method, name, result)

		return result

	def _validate_receipt(self, method: str, name: str, receipt: dict) -> None:
		valid = receipt.get("name") == name and receipt.get("region") == self.region
		if method in {"create_bucket", "rotate_credentials"}:
			credentials = receipt.get("credentials")
			valid = (
				valid
				and isinstance(credentials, dict)
				and all(
					isinstance(credentials.get(key), str) and credentials[key]
					for key in ("access_key", "secret_access_key")
				)
			)
		elif method == "get_usage":
			valid = valid and isinstance(receipt.get("usage"), dict)
		elif method in {"get_allowed_origins", "set_allowed_origins"}:
			valid = valid and isinstance(receipt.get("allowed_origins"), list)
		elif method == "get_signed_url":
			valid = valid and isinstance(receipt.get("url"), str)

		if not valid:
			raise ObjectStorageRequestUncertain()

	@staticmethod
	def _read_response(response: requests.Response) -> dict:
		if not 200 <= response.status_code < 300:
			frappe.logger().warning("Cargo object-storage request returned HTTP %s.", response.status_code)
			if response.status_code == 404:
				raise ObjectStorageNotFound(_("The bucket does not exist."))
			if 400 <= response.status_code < 500:
				# Thrown, not raised: Frappe sends a caller the message log, not the exception's text.
				frappe.throw(
					ObjectStorageClient._read_validation_message(response)
					or _("Object storage request was rejected."),
					ObjectStorageRejected,
				)
			raise ObjectStorageRequestUncertain()

		try:
			payload = response.json()
		except ValueError as error:
			raise ObjectStorageRequestUncertain() from error

		message = payload.get("message") if isinstance(payload, dict) else None
		if not isinstance(message, dict):
			raise ObjectStorageRequestUncertain()

		return message

	@staticmethod
	def _read_validation_message(response: requests.Response) -> str | None:
		"""The message Cargo threw for a request it found invalid, such as a taken or badly
		formed bucket name. Other refusals stay generic: they describe Cargo, not the request."""
		if response.status_code != 417:
			return None

		try:
			messages = frappe.parse_json(response.json()["_server_messages"])
			message = frappe.parse_json(messages[-1])["message"]
		except (ValueError, KeyError, IndexError, TypeError):
			return None

		return frappe.utils.strip_html(message) if isinstance(message, str) else None

	def create_bucket(self, name: str, tags: dict[str, str] | None = None) -> dict:
		"""Create a bucket and return the credentials. Cargo records `tags` on the bucket."""
		return self._call("create_bucket", name, tags=tags or {})

	def delete_bucket(self, name: str) -> dict:
		"""Delete a bucket."""
		return self._call("delete_bucket", name)

	def rotate_credentials(self, name: str, access_key: str) -> dict:
		"""Replace one of a bucket's keys and return the new one. Cargo makes the new key
		before it deletes `access_key`, so a failed rotation keeps the old key working."""
		return self._call("rotate_credentials", name, access_key=access_key)

	def get_usage(self, name: str) -> dict:
		"""What a bucket holds, against its caps."""
		return self._call("get_usage", name)

	def set_quota(self, name: str, size_gib: int, max_objects: int) -> dict:
		"""Cap a bucket's total size and object count. Zero lifts a cap."""
		return self._call("set_quota", name, size_gib=size_gib, max_objects=max_objects)

	def get_allowed_origins(self, name: str) -> dict:
		"""The websites that may call a bucket from a browser, besides the Central dashboard."""
		return self._call("get_allowed_origins", name)

	def get_signed_url(self, name: str, endpoint_url: str, operation: str, params: dict | None = None) -> str:
		"""A short-lived S3 URL for one list, download, upload or batch delete, signed by Cargo
		with a key it holds. Cargo Settings decide which operations it signs and for how long.
		Central and the browser call the URL, so it must be at the bucket's own endpoint."""
		url = self._call(
			"get_signed_url", name, endpoint_url=endpoint_url, operation=operation, params=params or {}
		)["url"]
		if not url.startswith(f"{endpoint_url.rstrip('/')}/"):
			raise ObjectStorageRequestUncertain()

		return url

	def get_access_key(self, name: str, endpoint_url: str) -> str:
		"""The ID of the bucket's key now. Cargo has no call for it, but a URL it signs names the key."""
		url = self.get_signed_url(name, endpoint_url, "list_objects_v2")
		credential = parse_qs(urlsplit(url).query).get("X-Amz-Credential")
		if not credential:
			raise ObjectStorageRequestUncertain()

		return credential[0].split("/")[0]

	def set_allowed_origins(self, name: str, origins: list[str]) -> dict:
		"""Replace the websites that may call a bucket from a browser. Cargo always allows the
		Central dashboard, and refuses the call on a Garage that would ignore the origins."""
		return self._call("set_allowed_origins", name, origins=origins)


class BucketInteractions:
	"""Browse, download, upload and delete one bucket's objects through URLs Cargo signs, so
	Central holds no bucket key. Central makes list and delete requests itself. Download and upload
	URLs reach a browser, except for a file that Central must read or check first."""

	MAXIMUM_PAGE_SIZE = 1000
	MAXIMUM_DELETE_COUNT = 1000

	def __init__(self, region: str, bucket_name: str, endpoint_url: str):
		self.cargo = ObjectStorageClient.from_region(region)
		self.bucket_name = bucket_name
		self.endpoint_url = endpoint_url

	def get_signed_url(self, operation: str, **params) -> str:
		return self.cargo.get_signed_url(self.bucket_name, self.endpoint_url, operation, params)

	def fetch_objects(self, prefix: str = "", offset: str | None = None, limit: int = 100) -> dict:
		"""One page of the bucket's objects and folders under `prefix`."""
		params = {
			"Prefix": prefix,
			"Delimiter": "/",
			"MaxKeys": max(1, min(int(limit), self.MAXIMUM_PAGE_SIZE)),
		}
		if offset:
			params["ContinuationToken"] = offset

		page = self._list(**params)

		return {
			"objects": [
				{
					"key": item["Key"],
					"size_bytes": item["Size"],
					"last_modified": item["LastModified"].isoformat(),
					"etag": item["ETag"].strip('"'),
				}
				for item in page.get("Contents", [])
			],
			"folders": [folder["Prefix"] for folder in page.get("CommonPrefixes", [])],
			"next_offset": page.get("NextContinuationToken"),
		}

	def get_download_url(self, key: str) -> str:
		"""A download link for the browser, so Central never streams the bytes."""
		# A signed URL is made without asking S3, so look first: a link to nothing is a dead end.
		found = self._list(Prefix=key, MaxKeys=1).get("Contents", [])
		if not found or found[0]["Key"] != key:
			raise ObjectStorageNotFound(_("The bucket or object does not exist."))

		return self.get_signed_url("get_object", Key=key)

	def open_object(
		self, key: str, headers: dict[str, str] | None = None, maximum_bytes: int | None = None
	) -> requests.Response:
		"""An object's content for Central to send on. Without `maximum_bytes` it is an open stream that
		the caller closes. With it, the object is read here, and a larger one is refused."""
		validate_object_key(key)
		url = self.get_download_url(key)
		try:
			response = send_limited_request(
				"GET", url, headers=headers, timeout=(5, 20), total_seconds=60, maximum_bytes=maximum_bytes
			)
		except requests.RequestException as error:
			raise ObjectStorageConnectionError(_("Object storage could not be reached.")) from error

		try:
			self._check_status(response)
		except ObjectStorageRejected:
			response.close()
			raise

		return response

	def get_upload_url(self, key: str, content_type: str) -> str:
		"""An upload link for the browser. It must send the same Content-Type, because it is signed."""
		return self.get_signed_url("put_object", Key=key, ContentType=content_type)

	def delete_objects(self, keys: list[str], prefixes: list[str]) -> int:
		"""Delete objects and everything under each folder prefix in one S3 call. Refuses more
		than MAXIMUM_DELETE_COUNT objects before it deletes any."""
		targets = set(keys)
		for prefix in prefixes:
			page = self._list(Prefix=prefix, MaxKeys=self.MAXIMUM_DELETE_COUNT)
			if page.get("IsTruncated"):
				self._refuse_large_delete()
			targets.update(item["Key"] for item in page.get("Contents", []))

		if len(targets) > self.MAXIMUM_DELETE_COUNT:
			self._refuse_large_delete()
		if not targets:
			return 0

		delete = {"Objects": [{"Key": key} for key in sorted(targets)], "Quiet": True}
		body = create_serializer("rest-xml").serialize_to_request(
			{"Bucket": self.bucket_name, "Delete": delete}, s3_model().operation_model("DeleteObjects")
		)["body"]
		result = self._request("DeleteObjects", "post", self.get_signed_url("delete_objects"), data=body)
		if result.get("Errors"):
			raise ObjectStorageRejected(_("Object storage did not delete some objects."))

		return len(targets)

	def delete_bucket(self) -> None:
		"""Delete every object, a page at a time, then the bucket, which Cargo refuses while it holds
		objects. A bucket that is gone already counts as deleted."""
		try:
			while keys := [
				item["Key"] for item in self._list(MaxKeys=self.MAXIMUM_DELETE_COUNT).get("Contents", [])
			]:
				self.delete_objects(keys, [])
			self.cargo.delete_bucket(self.bucket_name)
		except ObjectStorageNotFound:
			pass

	def _list(self, **params) -> dict:
		page = self._request("ListObjectsV2", "get", self.get_signed_url("list_objects_v2", **params))
		# boto3 signs every list with EncodingType=url, so S3 sends the keys percent-encoded.
		decode_list_object_v2(page, context={"encoding_type_auto_set": True})
		return page

	def _refuse_large_delete(self) -> None:
		frappe.throw(
			_("Delete at most {0} objects at a time.").format(self.MAXIMUM_DELETE_COUNT),
			ObjectStorageDeleteTooLarge,
		)

	@staticmethod
	def _request(operation: str, method: str, url: str, **arguments) -> dict:
		"""Send one signed request and read S3's answer as boto3 would return it."""
		try:
			response = requests.request(method, url, timeout=(5, 20), allow_redirects=False, **arguments)
		except requests.RequestException as error:
			raise ObjectStorageConnectionError(_("Object storage could not be reached.")) from error

		BucketInteractions._check_status(response)
		try:
			return create_parser("rest-xml").parse(
				{
					"status_code": response.status_code,
					"headers": response.headers,
					"body": response.content,
				},
				s3_model().operation_model(operation).output_shape,
			)
		except ResponseParserError as error:
			raise ObjectStorageRejected(_("Object storage sent an answer Central cannot read.")) from error

	@staticmethod
	def _check_status(response: requests.Response) -> None:
		if response.status_code == 404:
			raise ObjectStorageNotFound(_("The bucket or object does not exist."))
		if not 200 <= response.status_code < 300:
			raise ObjectStorageRejected(_("Object storage refused the request."))


@cache
def s3_model() -> ServiceModel:
	"""botocore's description of the S3 API, which reads and writes its XML."""
	return get_session().get_service_model("s3")


def validate_delete_targets(keys: list[str], prefixes: list[str]) -> None:
	"""Keys and folder prefixes a delete may take. A folder ends in `/`."""
	if not keys and not prefixes:
		frappe.throw(_("Choose what to delete."))

	for key in keys:
		validate_object_key(key)
	for prefix in prefixes:
		validate_object_key(prefix)
		if not prefix.endswith("/"):
			frappe.throw(_("A folder must end in '/'."))


def validate_object_key(key: str | None) -> None:
	"""An object key or folder prefix that names something inside the bucket. An empty
	prefix would match the whole bucket."""
	if not key or not isinstance(key, str):
		frappe.throw(_("Choose an object."))
	if key.startswith("/") or ".." in key.split("/") or len(key.encode()) > 1024:
		frappe.throw(
			_(
				"'{0}' is not a valid file or folder name. Use a name of at most 1024 bytes, without a leading slash or a '..' path segment."
			).format(key)
		)
