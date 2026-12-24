# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Shared fixtures for central tests."""

import typing
import unittest
from contextlib import contextmanager

import frappe
from frappe.auth import validate_auth
from frappe.utils import set_request


def set_request_ip(test_case: unittest.TestCase, ip: str = "203.0.113.9") -> None:
	"""Give the test the caller IP a request always has, and put back the previous one after it."""
	test_case.addCleanup(setattr, frappe.local, "request_ip", getattr(frappe.local, "request_ip", None))
	frappe.local.request_ip = ip


def ensure_region(region: str) -> str:
	"""Create the Region master if it isn't there yet."""
	if not frappe.db.exists("Region", region):
		frappe.get_doc({"doctype": "Region", "region": region}).insert(ignore_permissions=True)
	return region


def ensure_atlas_instance(region: str, **overrides) -> str:
	"""Create the region a test wants to put resources in, connection-configured."""
	ensure_region(region)
	if not frappe.db.get_value("Region", region, "base_url"):
		doc = frappe.get_doc("Region", region)
		doc.update({"base_url": f"https://{region}.atlas.example.test", "status": "Active", **overrides})
		doc.save(ignore_permissions=True)
	return region


def ensure_server(resource_id: str, team: str, region: str = "scope-test", **fields) -> str:
	"""A Running server of `team`, recreated so each test starts from the same row."""
	ensure_atlas_instance(region)
	if frappe.db.exists("Virtual Machine", resource_id):
		frappe.delete_doc("Virtual Machine", resource_id, force=True, ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "Virtual Machine",
			"resource_id": resource_id,
			"team": team,
			"region": region,
			"status": "Running",
			**fields,
		}
	).insert(ignore_permissions=True)
	return resource_id


# A 1x1 transparent PNG.
TEST_PNG = bytes.fromhex(
	"89504e470d0a1a0a0000000d4948445200000001000000010806000000"
	"1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def upload_test_image(doctype: str, name: str, fieldname: str) -> str:
	"""Attach a small public image to a document field, as upload_file would, and return its URL."""
	file = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"test-{frappe.generate_hash(length=8)}.png",
			"attached_to_doctype": doctype,
			"attached_to_name": name,
			"attached_to_field": fieldname,
			"is_private": 0,
			# Unique bytes: Frappe reuses the URL of any File with the same content.
			"content": TEST_PNG + frappe.generate_hash().encode(),
		}
	).insert()
	return file.file_url


@contextmanager
def central_limit(fieldname: str, value: int | str):
	"""Set one Central Settings limit for the block, then put the old value back."""
	previous = frappe.db.get_single_value("Central Settings", fieldname)
	frappe.db.set_single_value("Central Settings", fieldname, value)
	frappe.clear_document_cache("Central Settings", "Central Settings")
	try:
		yield
	finally:
		frappe.db.set_single_value("Central Settings", fieldname, previous)
		frappe.clear_document_cache("Central Settings", "Central Settings")


def set_policy_versions(
	test, terms_version: str | None = "terms-v1", privacy_version: str | None = "privacy-v1"
):
	"""Set the Terms and Privacy Policy versions a signup logs, until the test ends."""
	for fieldname, value in (("terms_version", terms_version), ("privacy_version", privacy_version)):
		previous = frappe.db.get_single_value("Central Settings", fieldname)
		frappe.db.set_single_value("Central Settings", fieldname, value)
		test.addCleanup(frappe.db.set_single_value, "Central Settings", fieldname, previous)


def set_helpdesk_caller(test, user: str) -> None:
	"""Name the user Helpdesk calls Central as, until the test ends."""
	frappe.db.set_single_value("Central Settings", "helpdesk_caller", user)
	test.addCleanup(frappe.db.set_single_value, "Central Settings", "helpdesk_caller", None)


@contextmanager
def oauth_request(user: str):
	"""Sign `user` in with an OAuth bearer token, the way a request from a connected app does."""
	previous_user = frappe.session.user
	request, login_manager = (
		getattr(frappe.local, "request", None),
		getattr(frappe.local, "login_manager", None),
	)
	frappe.set_user("Administrator")
	client = {"doctype": "OAuth Client", "app_name": "connected-app", "scopes": "all openid"}
	redirect = "http://localhost/callback"
	client = frappe.get_doc({**client, "redirect_uris": redirect, "default_redirect_uri": redirect}).insert()
	token = frappe.generate_hash(length=30)
	bearer = {"client": client.name, "user": user, "scopes": "all openid", "access_token": token}
	frappe.get_doc(
		{"doctype": "OAuth Bearer Token", "status": "Active", "expires_in": 3600, **bearer}
	).insert()

	frappe.set_user("Guest")
	frappe.local.login_manager = frappe._dict(user="Guest")
	path = "/api/method/central.api.identity.my_teams"
	set_request(path=path, headers={"Authorization": f"Bearer {token}"})
	try:
		validate_auth()
		yield
	finally:
		frappe.local.request, frappe.local.login_manager = request, login_manager
		frappe.set_user(previous_user)


def assert_matches_model(test, value: dict, model) -> None:
	"""`value` has the keys of `model`, a response TypedDict, and its yes/no fields are booleans.
	Frappe does not check return hints, so this keeps a model from drifting from its endpoint."""
	hints = typing.get_type_hints(model)
	test.assertLessEqual(set(model.__required_keys__), set(value), model.__name__)
	test.assertLessEqual(set(value), set(hints), model.__name__)
	for key, hint in hints.items():
		if hint is bool and key in value:
			test.assertIsInstance(value[key], bool, f"{model.__name__}.{key}")
