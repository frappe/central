# Copyright (c) 2026, frappe and Contributors
# See license.txt

import hashlib
import random

import frappe
import jwt
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request

from central.api.flock import datum_token
from central.central.doctype.central_sso_settings.central_sso_settings import CentralSSOSettings
from central.tests.utils import ensure_atlas_instance

TOKEN = "flock-token-1"


class TestFlockDatumToken(IntegrationTestCase):
	"""Flock's own credential mints a write token for a `flock:` machine, and for nothing else. The Grove
	API tests cover the checks that both services share."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.region_id = random.randint(1, 65535)
		self.region = ensure_atlas_instance("flock-api-region", atlas_region_id=str(self.region_id))
		frappe.db.set_value("Region", self.region, "atlas_region_id", str(self.region_id))
		CentralSSOSettings.instance().initialize_signing_key("atlas")
		self.set_hash("Central Settings", "flock_token_hash", TOKEN)
		frappe.local.request_ip = f"10.8.{random.randint(0, 255)}.{random.randint(1, 254)}"
		frappe.set_user("Guest")

	def set_hash(self, doctype, field, token):
		frappe.db.set_single_value(doctype, field, hashlib.sha256(token.encode()).hexdigest())

	def call(self, resource_id, headers):
		set_request(method="GET", path="/api/method/central.api.flock.datum_token", headers=headers)
		return datum_token(self.region, resource_id)

	def test_flocks_token_gets_a_write_token_for_its_machine(self):
		answer = self.call("flock:media-1", {"X-Flock-Token": TOKEN})
		claims = jwt.decode(answer["token"], options={"verify_signature": False})
		self.assertEqual("flock:media-1", claims["resource_id"])
		self.assertEqual(["write"], claims["access"])
		self.assertEqual(f"atlas-datum:{self.region_id}", claims["aud"])

	def test_a_resource_outside_flocks_namespace_is_refused(self):
		for resource_id in ("grove:mc-1", "central", "flock:"):
			with self.assertRaises(frappe.ValidationError):
				self.call(resource_id, {"X-Flock-Token": TOKEN})

	def test_groves_token_does_not_open_flocks_route(self):
		self.set_hash("AI Settings", "grove_token_hash", "grove-token-1")
		for headers in ({"X-Flock-Token": "grove-token-1"}, {"X-Grove-Token": "grove-token-1"}):
			with self.assertRaises(frappe.AuthenticationError):
				self.call("flock:media-1", headers)
