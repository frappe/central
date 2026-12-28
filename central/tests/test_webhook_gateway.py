# Copyright (c) 2026, frappe and Contributors
# See license.txt

import base64
import hashlib
import hmac
import json
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime, set_request
from frappe.utils.password import decrypt

from central.api.webhooks import receive
from central.integrations.oauth.oauth import PROVIDER
from central.integrations.oauth.routes import (
	ROUTE,
	delete_routes,
	get_route_name,
	make_webhook_secret,
	save_route,
)
from central.integrations.oauth.setup import ensure_email_oauth_providers
from central.integrations.oauth.sites import CallingSite
from central.integrations.oauth.webhook_gateway import (
	EVENT,
	deliver_due_events,
	deliver_site_events,
	get_retry_wait,
	purge_events,
)
from central.permissions import (
	provider_webhook_event_has_permission,
	provider_webhook_event_query_conditions,
)
from central.tests import test_email_oauth, test_meta_signin
from central.tests.test_email_oauth import site_key_of

VERIFIER = "intuit-verifier-token"
SITE_KEY = b"the 32-byte key of a test site.."
SITE_SECRET = "whsec_" + base64.b64encode(SITE_KEY).decode()
POST = "central.integrations.oauth.webhook_gateway.requests.post"


def cloud_event(realm_id: str, event_id: str | None = None, **values) -> dict:
	return {
		"specversion": "1.0",
		"id": event_id or frappe.generate_hash(length=12),
		"type": "qbo.customer.updated.v1",
		"time": "2026-12-01T10:00:00Z",
		"intuitentityid": "42",
		"intuitaccountid": realm_id,
		**values,
	}


def intuit_signature(body: bytes, secret: str | bytes = VERIFIER) -> str:
	key = secret if isinstance(secret, bytes) else secret.encode()
	return base64.b64encode(hmac.new(key, body, hashlib.sha256).digest()).decode()


class TestWebhookGateway(IntegrationTestCase):
	setUp_site = test_email_oauth.TestEmailOAuth.setUp
	add_domain = test_meta_signin.TestMetaSignIn.add_domain

	def setUp(self):
		self.setUp_site()
		# the delivery job commits after each event; here the test's rollback must still undo everything
		self.enterContext(patch.object(frappe.db, "commit"))
		self.enqueue = self.enterContext(patch("frappe.enqueue"))
		ensure_email_oauth_providers()
		self.set_verifier(VERIFIER)
		self.realm_id = str(int(frappe.generate_hash(length=10), 16))
		self.route = get_route_name("quickbooks", self.realm_id)
		save_route(
			"quickbooks",
			self.realm_id,
			CallingSite(self.team, self.server, self.site, site_key=self.site_key),
			SITE_SECRET,
		)

	def set_verifier(self, secret: str) -> None:
		provider = frappe.get_doc(PROVIDER, "quickbooks")
		provider.webhook_secret = secret
		provider.save()

	def post(self, body, signature: str | None = None, provider: str = "quickbooks"):
		raw = body if isinstance(body, bytes) else json.dumps(body).encode()
		set_request(
			method="POST",
			path="/api/method/central.api.webhooks.receive",
			query_string={"provider": provider},
			data=raw,
			headers={
				"Content-Type": "application/json",
				"intuit-signature": intuit_signature(raw) if signature is None else signature,
			},
		)
		frappe.local.request_ip = "203.0.113.10"  # the rate limit counts by address
		return receive()

	def get_events(self, **filters) -> list:
		return frappe.get_all(
			EVENT,
			{"account_id": self.realm_id, **filters},
			["name", "status", "attempts", "last_status_code", "last_error", "next_attempt_at", "body"],
			order_by="creation asc",
		)

	def store_event(self) -> str:
		self.post([cloud_event(self.realm_id)])
		return self.get_events()[-1].name

	def deliver(self, *replies):
		"""Run the site's job against a site that answers `replies`: a status code or an exception each."""
		answers = [reply if isinstance(reply, Exception) else Mock(status_code=reply) for reply in replies]
		with patch(POST, side_effect=answers) as post:
			deliver_site_events(self.site)
		return post

	# Receive

	def test_an_event_is_stored_encrypted_and_its_site_is_queued(self):
		event = cloud_event(self.realm_id)

		self.assertEqual(self.post([event]).status_code, 200)

		(stored,) = self.get_events()
		self.assertEqual(stored.status, "Queued")
		self.assertNotIn(self.realm_id, stored.body)
		self.assertEqual(
			json.loads(decrypt(stored.body)),
			{
				"provider": "quickbooks",
				"account_id": self.realm_id,
				"event_id": event["id"],
				"type": "qbo.customer.updated.v1",
				"occurred_at": "2026-12-01T10:00:00Z",
				"resource": {"type": "customer", "id": "42"},
				"data": event,
			},
		)
		self.assertEqual(self.enqueue.call_args.kwargs["site_name"], self.site)
		self.assertTrue(self.enqueue.call_args.kwargs["enqueue_after_commit"])

	def test_a_wrong_signature_stores_nothing(self):
		body = [cloud_event(self.realm_id)]
		for signature in ("", "wrong", "é", intuit_signature(b"another body")):
			with self.subTest(signature=signature):
				self.assertEqual(self.post(body, signature).status_code, 401)
		self.assertEqual(self.get_events(), [])

	def test_a_provider_with_no_webhook_secret_refuses_every_call(self):
		body = json.dumps([cloud_event(self.realm_id)]).encode()
		self.assertEqual(
			self.post(body, intuit_signature(body, ""), provider="quickbooks-sandbox").status_code, 401
		)

	def test_a_replaced_verifier_token_is_accepted_for_seven_days(self):
		self.set_verifier("new-verifier-token")
		self.assertEqual(self.post([cloud_event(self.realm_id)]).status_code, 200)

		frappe.db.set_value(
			PROVIDER, "quickbooks", "webhook_secret_rotated_at", add_to_date(now_datetime(), days=-8)
		)
		frappe.clear_document_cache(PROVIDER, "quickbooks")
		self.assertEqual(self.post([cloud_event(self.realm_id)]).status_code, 401)

	def test_a_repeated_delivery_is_stored_once(self):
		event = cloud_event(self.realm_id)
		self.post([event])
		self.assertEqual(self.post([event, cloud_event(self.realm_id)]).status_code, 200)
		self.assertEqual(len(self.get_events()), 2)

	def test_one_delivery_is_split_by_company_and_an_unknown_company_keeps_no_body(self):
		unknown = f"9{self.realm_id}"
		self.post([cloud_event(self.realm_id), cloud_event(unknown)])

		self.assertEqual(self.get_events()[0].status, "Queued")
		(dropped,) = frappe.get_all(EVENT, {"account_id": unknown}, ["status", "body", "site"])
		self.assertEqual((dropped.status, dropped.body, dropped.site), ("Dropped", None, None))
		self.assertEqual(self.enqueue.call_count, 1)

	def test_requests_that_are_no_webhook_are_refused(self):
		for provider in ("", "missing", "google", "meta"):
			with self.subTest(provider=provider):
				self.assertEqual(self.post([], provider=provider).status_code, 404)
		self.assertEqual(self.post(b"not json").status_code, 400)
		self.assertEqual(self.post(b" " * (1024 * 1024 + 1)).status_code, 413)

	def test_a_storage_failure_asks_for_a_retry_and_logs_no_body(self):
		event = cloud_event(self.realm_id, note="private-note")
		error = Exception("Duplicate entry private-note")
		with (
			patch.object(frappe.db, "bulk_insert", side_effect=error),
			patch.object(frappe.db, "rollback"),
			patch("frappe.log_error") as log_error,
		):
			self.assertEqual(self.post([event]).status_code, 500)
			self.assertEqual(frappe.local.form_dict, {})
		self.assertNotIn("private-note", str(log_error.call_args))

	# Deliver

	def test_the_site_gets_a_signed_event_and_the_body_is_deleted(self):
		name = self.store_event()
		body = decrypt(self.get_events()[0].body)

		post = self.deliver(200)

		self.assertEqual(
			post.call_args.args[0],
			f"https://{self.site}/api/method/quickbooks_integration.api.webhooks.receive",
		)
		sent = post.call_args.kwargs
		self.assertFalse(sent["allow_redirects"])
		self.assertEqual(sent["data"].decode(), body)
		self.assertEqual(sent["headers"]["webhook-id"], name)
		content = f"{name}.{sent['headers']['webhook-timestamp']}.{body}".encode()
		self.assertEqual(sent["headers"]["webhook-signature"], f"v1,{intuit_signature(content, SITE_KEY)}")
		(event,) = self.get_events()
		self.assertEqual((event.status, event.attempts, event.body), ("Delivered", 1, None))

	def test_after_a_new_sign_in_the_event_is_signed_with_both_secrets_for_a_day(self):
		save_route(
			"quickbooks",
			self.realm_id,
			CallingSite(self.team, self.server, self.site, site_key=self.site_key),
			make_webhook_secret(),
		)
		self.store_event()
		signatures = self.deliver(200).call_args.kwargs["headers"]["webhook-signature"]
		self.assertEqual(len(signatures.split(" ")), 2)

		frappe.db.set_value(ROUTE, self.route, "proved_at", add_to_date(now_datetime(), hours=-25))
		self.store_event()
		signatures = self.deliver(200).call_args.kwargs["headers"]["webhook-signature"]
		self.assertEqual(len(signatures.split(" ")), 1)

	def test_a_site_that_is_down_holds_all_its_events_until_the_retry(self):
		self.store_event()
		self.store_event()
		for reply in (requests.ConnectionError("no route to private-host"), 503):
			with self.subTest(reply=reply):
				frappe.db.set_value(EVENT, {"site": self.site}, "next_attempt_at", now_datetime())
				self.assertEqual(self.deliver(reply).call_count, 1)
				for event in self.get_events():
					self.assertGreater(event.next_attempt_at, now_datetime())
					self.assertNotIn("private-host", event.last_error or "")
					self.assertTrue(event.body)

	def test_a_route_that_fails_does_not_hold_the_other_companies_of_its_site(self):
		other = f"9{self.realm_id}"
		save_route(
			"quickbooks",
			other,
			CallingSite(self.team, self.server, self.site, site_key=self.site_key),
			make_webhook_secret(),
		)
		for reply in (401, 403, 404, requests.ReadTimeout()):
			with self.subTest(reply=reply):
				frappe.db.delete(EVENT, {"site": self.site})
				self.store_event()
				self.store_event()
				self.post([cloud_event(other)])

				# the failing company is tried once, and its second event waits
				self.assertEqual(self.deliver(reply, 200).call_count, 2)

				self.assertEqual({event.status for event in self.get_events()}, {"Queued", "Retrying"})
				self.assertEqual(frappe.db.get_value(EVENT, {"account_id": other}, "status"), "Delivered")

	def test_a_second_site_gets_its_events_at_its_own_address(self):
		host, account_id = self.add_domain(self.site), f"8{self.realm_id}"
		second = CallingSite(
			self.team, self.server, site_name="second.local", host=host, site_key=site_key_of("second.local")
		)
		save_route("quickbooks", account_id, second, make_webhook_secret())
		self.store_event()
		self.post([cloud_event(account_id)])

		self.deliver(503)  # the first site is down, and the second site has its own queue
		with patch(POST, return_value=Mock(status_code=200)) as post:
			deliver_site_events(host)

		self.assertEqual(post.call_count, 1)
		self.assertTrue(post.call_args.args[0].startswith(f"https://{host}/"))
		self.assertEqual(frappe.db.get_value(EVENT, {"account_id": account_id}, "status"), "Delivered")

	def test_a_domain_that_left_the_server_gets_no_event(self):
		host, account_id = self.add_domain(self.site), f"8{self.realm_id}"
		second = CallingSite(
			self.team, self.server, site_name="second.local", host=host, site_key=site_key_of("second.local")
		)
		save_route("quickbooks", account_id, second, make_webhook_secret())
		self.post([cloud_event(account_id)])
		frappe.db.delete("Site Domain", {"name": host})

		with patch(POST) as post:
			deliver_site_events(host)

		post.assert_not_called()
		self.assertEqual(frappe.db.get_value(EVENT, {"account_id": account_id}, "status"), "Retrying")

	def test_one_event_the_site_refuses_does_not_hold_the_next(self):
		self.store_event()
		self.store_event()
		self.deliver(500, 200)
		self.assertCountEqual([event.status for event in self.get_events()], ["Retrying", "Delivered"])

	def test_the_wait_between_tries_doubles_up_to_an_hour(self):
		with patch("central.integrations.oauth.webhook_gateway.random.uniform", return_value=1):
			self.assertEqual([get_retry_wait(n) for n in (1, 2, 3, 20)], [30, 60, 120, 3600])

	def test_the_sweep_queues_due_sites_and_gives_up_after_a_day(self):
		old, due = self.store_event(), self.store_event()
		frappe.db.set_value(EVENT, old, "queued_at", add_to_date(now_datetime(), hours=-25))
		self.enqueue.reset_mock()

		deliver_due_events()

		self.assertEqual(frappe.db.get_value(EVENT, old, "status"), "Dead")
		self.assertEqual(frappe.db.get_value(EVENT, due, "status"), "Queued")
		self.assertIn(self.site, [call.kwargs["site_name"] for call in self.enqueue.call_args_list])

	def test_a_dead_event_can_be_sent_again_only_by_a_system_manager(self):
		name = self.store_event()
		event = frappe.get_doc(EVENT, name)
		self.assertRaises(frappe.ValidationError, event.replay)
		event.db_set({"status": "Dead", "next_attempt_at": None})

		with self.set_user(self.owner):
			self.assertRaises(frappe.PermissionError, event.replay)
		event.replay()

		self.deliver(200)
		self.assertEqual(self.get_events()[0].status, "Delivered")

	def test_a_410_ends_the_route_except_just_after_the_sign_in(self):
		self.store_event()
		self.deliver(410)
		self.assertTrue(frappe.db.exists(ROUTE, self.route))
		self.assertEqual(self.get_events()[0].status, "Retrying")

		frappe.db.set_value(ROUTE, self.route, "proved_at", add_to_date(now_datetime(), minutes=-11))
		frappe.db.set_value(EVENT, {"site": self.site}, "next_attempt_at", now_datetime())
		self.deliver(410)
		self.assertFalse(frappe.db.exists(ROUTE, self.route))
		self.assertEqual(self.get_events(), [])

	def test_a_disconnect_during_the_post_ends_quietly(self):
		for status in (200, 503):
			with self.subTest(status=status):
				save_route(
					"quickbooks",
					self.realm_id,
					CallingSite(self.team, self.server, self.site, site_key=self.site_key),
					SITE_SECRET,
				)
				self.store_event()

				def disconnect_then_answer(*args, status_code=status, **kwargs):
					delete_routes(name=self.route)
					return Mock(status_code=status_code)

				with patch(POST, side_effect=disconnect_then_answer), patch("frappe.log_error") as log_error:
					deliver_site_events(self.site)
				log_error.assert_not_called()
				self.assertEqual(self.get_events(), [])

	def test_an_unexpected_failure_logs_no_body_and_no_secret(self):
		self.store_event()
		body = decrypt(self.get_events()[0].body)
		with (
			patch(POST, return_value=Mock(status_code=200)),
			patch.object(frappe.db, "set_value", side_effect=Exception(body)),
			patch.object(frappe.db, "rollback"),
			patch("frappe.log_error") as log_error,
		):
			deliver_site_events(self.site)
		log_error.assert_called_once()
		self.assertNotIn(self.realm_id, str(log_error.call_args))
		self.assertNotIn(SITE_SECRET, str(log_error.call_args))

	# Clean up and access

	def test_old_dead_bodies_and_old_events_are_deleted(self):
		dead, old = self.store_event(), self.store_event()
		frappe.db.set_value(
			EVENT, dead, {"status": "Dead", "queued_at": add_to_date(now_datetime(), days=-9)}
		)
		frappe.db.set_value(EVENT, old, "received_at", add_to_date(now_datetime(), days=-31))

		purge_events()

		(event,) = self.get_events()
		self.assertEqual((event.name, event.body), (dead, None))

	def test_only_a_system_manager_reaches_an_event(self):
		event = frappe.get_doc(EVENT, self.store_event())
		with self.set_user(self.owner):
			self.assertEqual(provider_webhook_event_query_conditions(), "1 = 0")
			self.assertFalse(provider_webhook_event_has_permission(event))
		self.assertEqual(provider_webhook_event_query_conditions(), "")
		self.assertTrue(provider_webhook_event_has_permission(event))
