"""Receive every provider's webhooks at one endpoint, and send each event to the site its account is connected to.

A provider waits only a few seconds, so the request checks, stores and answers. One job per site sends its events,
so a site that is down delays no other site. Sites get one format from every provider: the Standard Webhooks
signature (standardwebhooks.com) over a small JSON envelope.

Nothing here logs a body, a secret or an exception's text, because a database error can quote the body.
"""

import base64
import hashlib
import hmac
import json
import random
import time
import traceback

import frappe
import requests
from frappe.utils import add_to_date, now_datetime
from frappe.utils.password import decrypt, encrypt, get_decrypted_password
from werkzeug.wrappers import Request, Response

from central.integrations.oauth.adapters import InboundEvent, OAuthAdapter, get_adapter
from central.integrations.oauth.oauth import PROVIDER
from central.integrations.oauth.routes import ROUTE, WEBHOOK_SECRET_PREFIX, delete_routes
from central.integrations.oauth.sites import is_host_on_server

EVENT = "Provider Webhook Event"
QUEUE = "short"
MAX_BODY_BYTES = 1024 * 1024
SEND_TIMEOUT = (5, 10)  # seconds to connect, then to answer
JOB_SECONDS = 120  # the minute sweep continues a longer backlog
FIRST_RETRY_SECONDS = 30
LONGEST_RETRY_SECONDS = 60 * 60
RETRY_HOURS = 24
DEAD_BODY_DAYS = 7
EVENT_DAYS = 30
# A site saves its new secret only after Central saves the route, so for a while Central signs with both,
# and a 410 from a site that has not saved yet does not remove the route
PREVIOUS_SECRET_HOURS = 24
ROUTE_SETTLE_MINUTES = 10
# Which other events wait after a failure. A refused signature is usually one account with a wrong secret,
# and the site's other accounts must still get their events
ROUTE_REFUSED_CODES = {401, 403, 404}
SITE_DOWN_CODES = {429, 502, 503, 504}
WAITING = ("in", ("Queued", "Retrying"))
EVENT_FIELDS = (
	"name",
	"owner",
	"modified_by",
	"creation",
	"modified",
	"provider",
	"account_id",
	"route",
	"site",
	"status",
	"dedupe_key",
	"event_id",
	"event_type",
	"occurred_at",
	"received_at",
	"queued_at",
	"next_attempt_at",
	"body",
)


# Receive


def receive(provider: str, request: Request) -> Response:
	"""Answer one request of a provider: a handshake, or a delivery to check and store."""
	adapter = get_adapter(provider)
	if not adapter.site_webhook_path or not frappe.db.exists(PROVIDER, provider):
		return Response("Unknown provider", status=404)
	if len(request.get_data()) > MAX_BODY_BYTES:
		return Response("Body too large", status=413)

	# read even while new sign-ins are disabled, so connected accounts keep their webhooks
	webhook_secrets = frappe.get_cached_doc(PROVIDER, provider).get_webhook_secrets()
	handshake = adapter.answer_handshake(request, webhook_secrets)
	if handshake is not None:
		return handshake
	if not adapter.verify_webhook(request, webhook_secrets):
		frappe.logger("provider_webhooks").warning({"provider": provider, "refused": "signature"})
		return Response("Invalid signature", status=401)

	try:
		events = adapter.split_webhook(request)
	except ValueError:
		return Response("Unreadable body", status=400)
	store_events(provider, adapter, events)
	return adapter.acknowledge(events)


def store_events(provider: str, adapter: OAuthAdapter, events: list[InboundEvent]) -> None:
	"""Store each event once and queue the sites they go to. An event of an account with no site is
	counted without its body."""
	routes = {
		route.account_id: route
		for route in frappe.get_all(
			ROUTE,
			{"provider": provider, "account_id": ("in", list({event.account_id for event in events}))},
			["name", "account_id", "host"],
		)
	}
	rows = [get_event_row(provider, adapter, event, routes.get(event.account_id)) for event in events]
	# a repeated delivery has the same dedupe key, so the database keeps the first
	frappe.db.bulk_insert(EVENT, EVENT_FIELDS, rows, ignore_duplicates=True)
	for site in {routes[event.account_id].host for event in events if event.account_id in routes}:
		enqueue_delivery(site)


def get_event_row(provider: str, adapter: OAuthAdapter, event: InboundEvent, route: dict | None) -> tuple:
	now, user = now_datetime(), frappe.session.user
	key = json.dumps([provider, event.account_id, adapter.get_dedupe_key(event)])
	values = {
		"name": frappe.generate_hash(length=20),
		"owner": user,
		"modified_by": user,
		"creation": now,
		"modified": now,
		"provider": provider,
		"account_id": event.account_id[:140],
		"route": route.name if route else None,
		"site": route.host if route else None,
		"status": "Queued" if route else "Dropped",
		"dedupe_key": hashlib.sha256(key.encode()).hexdigest(),
		"event_id": event.event_id[:140],
		"event_type": event.event_type[:140],
		"occurred_at": event.occurred_at[:140],
		"received_at": now,
		"queued_at": now,
		"next_attempt_at": now if route else None,
		"body": encrypt(get_envelope(provider, event)) if route else None,
	}
	return tuple(values[field] for field in EVENT_FIELDS)


def get_envelope(provider: str, event: InboundEvent) -> str:
	"""The body every site gets, whichever provider sent the event."""
	return json.dumps(
		{
			"provider": provider,
			"account_id": event.account_id,
			"event_id": event.event_id,
			"type": event.event_type,
			"occurred_at": event.occurred_at,
			"resource": {"type": event.resource_type, "id": event.resource_id},
			"data": event.data,
		}
	)


# Deliver


def enqueue_delivery(site_name: str) -> None:
	"""One job per site at a time. An event stored while the job ends waits for the minute sweep."""
	frappe.enqueue(
		deliver_site_events,
		queue=QUEUE,
		job_id=f"provider-webhooks:{site_name}",
		deduplicate=True,
		enqueue_after_commit=True,
		site_name=site_name,
	)


def deliver_due_events() -> None:
	"""Every minute: give up on events that waited too long, and queue the sites with a due event."""
	now = now_datetime()
	frappe.db.set_value(
		EVENT,
		{"status": WAITING, "queued_at": ("<", add_to_date(now, hours=-RETRY_HOURS))},
		{"status": "Dead", "next_attempt_at": None},
	)
	due = {"status": WAITING, "next_attempt_at": ("<=", now)}
	for site_name in frappe.get_all(EVENT, due, pluck="site", distinct=True, order_by=None):
		enqueue_delivery(site_name)


def deliver_site_events(site_name: str) -> None:
	"""Send the site's due events, oldest first, until none is due or the site cannot take more."""
	stop_at = time.monotonic() + JOB_SECONDS
	while time.monotonic() < stop_at:
		due = frappe.get_all(
			EVENT,
			{"site": site_name, "status": WAITING, "next_attempt_at": ("<=", now_datetime())},
			pluck="name",
			order_by="creation asc",
			limit=1,
		)
		if not due:
			return
		try:
			is_site_up = deliver(due[0])
		except Exception as e:
			# a failed job would log its variables, and one of them is the body
			frappe.db.rollback()
			log_failure("Provider webhook could not be delivered", e)
			return
		# the site has the event now, so a later failure must not undo this
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		if not is_site_up:
			return


def deliver(event_name: str) -> bool:
	"""Send one event. Returns whether the site can take its next event."""
	fields = ["name", "provider", "route", "site", "attempts", "body"]
	event = frappe.db.get_value(EVENT, event_name, fields, as_dict=True)
	if not event:  # deleted with its route after the job read its name
		return True
	route = frappe.db.get_value(
		ROUTE, event.route, ["name", "site", "host", "server", "proved_at"], as_dict=True
	)
	if not route:
		# the account was disconnected while this event was being stored
		frappe.db.set_value(EVENT, event_name, {"status": "Dropped", "next_attempt_at": None, "body": None})
		return True

	status_code, error, held_by = send(event, route)
	if status_code and 200 <= status_code < 300:
		mark_delivered(event, status_code)
		return True
	if status_code == 410 and route.proved_at < add_to_date(now_datetime(), minutes=-ROUTE_SETTLE_MINUTES):
		# only the route read above: the site may have connected again during the POST. Its events go with it.
		delete_routes(name=route.name, proved_at=route.proved_at)
		return True

	mark_failed(event, status_code, error, held_by)
	return held_by != "site"


def send(event: dict, route: dict) -> tuple[int | None, str, str | None]:
	"""POST the event to the route's site. Returns the status code, or None with no answer, a short error,
	and whose other events a failure holds: the "route", the "site" or none."""
	if not is_host_on_server(route):
		return None, "The domain left the server", "site"
	try:
		body = decrypt(event.body)
		response = requests.post(
			f"https://{route.host}{get_adapter(event.provider).site_webhook_path}",
			data=body.encode(),
			headers={"Content-Type": "application/json", **sign(event.name, body, get_route_secrets(route))},
			timeout=SEND_TIMEOUT,
			allow_redirects=False,
		)
		return response.status_code, f"HTTP {response.status_code}", get_held_by(response.status_code)
	except requests.ReadTimeout as e:
		return None, type(e).__name__, "route"  # the site is up, but slow for this account
	except requests.RequestException as e:
		return None, type(e).__name__, "site"
	except Exception as e:
		log_failure("Provider webhook could not be sent", e)
		return None, type(e).__name__, None


def get_held_by(status_code: int) -> str | None:
	if status_code in SITE_DOWN_CODES:
		return "site"
	return "route" if status_code in ROUTE_REFUSED_CODES else None


def get_route_secrets(route: dict) -> list[str]:
	"""The current secret, then the one of the last sign-in while the site may still use it."""
	fields = ["webhook_secret"]
	if route.proved_at > add_to_date(now_datetime(), hours=-PREVIOUS_SECRET_HOURS):
		fields.append("previous_webhook_secret")
	secrets = [get_decrypted_password(ROUTE, route.name, field, raise_exception=False) for field in fields]
	return [secret for secret in secrets if secret]


def sign(message_id: str, body: str, secrets: list[str]) -> dict[str, str]:
	"""The Standard Webhooks headers, with one signature per secret. Signed again on each try, so the
	site can refuse an old timestamp."""
	timestamp = str(int(time.time()))
	content = f"{message_id}.{timestamp}.{body}".encode()
	keys = [base64.b64decode(secret.removeprefix(WEBHOOK_SECRET_PREFIX)) for secret in secrets]
	signatures = [
		"v1," + base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode() for key in keys
	]
	return {
		"webhook-id": message_id,
		"webhook-timestamp": timestamp,
		"webhook-signature": " ".join(signatures),
	}


def mark_delivered(event: dict, status_code: int) -> None:
	frappe.db.set_value(
		EVENT,
		event.name,
		{
			"status": "Delivered",
			"attempts": event.attempts + 1,
			"delivered_at": now_datetime(),
			"next_attempt_at": None,
			"last_status_code": status_code,
			"last_error": None,
			"body": None,
		},
	)


def mark_failed(event: dict, status_code: int | None, error: str, held_by: str | None) -> None:
	next_attempt_at = add_to_date(now_datetime(), seconds=get_retry_wait(event.attempts + 1))
	frappe.db.set_value(
		EVENT,
		event.name,
		{
			"status": "Retrying",
			"attempts": event.attempts + 1,
			"next_attempt_at": next_attempt_at,
			"last_status_code": status_code or 0,
			"last_error": error[:140],
		},
	)
	if held_by:
		frappe.db.set_value(
			EVENT,
			{held_by: event[held_by], "status": WAITING, "next_attempt_at": ("<", next_attempt_at)},
			"next_attempt_at",
			next_attempt_at,
		)


def get_retry_wait(attempts: int) -> int:
	"""Doubles after each try up to an hour. The random part keeps sites from coming back all at once."""
	wait = min(FIRST_RETRY_SECONDS * 2 ** (attempts - 1), LONGEST_RETRY_SECONDS)
	return round(wait * random.uniform(0.75, 1.25))


# Clean up


def purge_events() -> None:
	"""Daily: delete the bodies of old dead events, then the old events themselves."""
	now = now_datetime()
	frappe.db.set_value(
		EVENT,
		{"status": "Dead", "queued_at": ("<", add_to_date(now, hours=-RETRY_HOURS, days=-DEAD_BODY_DAYS))},
		"body",
		None,
	)
	frappe.db.delete(EVENT, {"received_at": ("<", add_to_date(now, days=-EVENT_DAYS))})


def log_failure(title: str, error: Exception) -> None:
	"""Log where the code failed and the kind of error. Frappe's own traceback holds each local variable."""
	frames = "".join(traceback.format_tb(error.__traceback__))
	frappe.log_error(title=title, message=f"{frames}{type(error).__name__}")
