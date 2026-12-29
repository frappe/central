import base64
from unittest.mock import patch
from uuid import UUID

import frappe
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from frappe.tests import IntegrationTestCase

from central.api.jwks import jwks_document
from central.central.doctype.central_sso_settings.central_sso_settings import CentralSSOSettings
from central.sso import mint_bridge_token
from central.tests.test_sso_keys import reset_signing_key

# What `SignedRequest.create` in the Bridge app gives for the key, time, ID and body of this test.
TOKEN = (
	"eyJhbGciOiJFZERTQSIsImtpZCI6IjU2NDc1YWE3NTQ2MzQ3NGMiLCJ0eXAiOiJicmlkZ2Urand0In0."
	"eyJpc3MiOiJjZW50cmFsIiwiYXVkIjoiY3JtIiwiaWF0IjoxODAwMDAwMDAwLCJleHAiOjE4MDAwMDAwNjAsImp0aS"
	"I6IjAwMDAwMDAwLTAwMDAtMDAwMC0wMDAwLTAwMDAwMDAwMDAwMSIsImJvZHlfc2hhMjU2IjoiMTI5YzQ2YmFhYzdm"
	"MjFjZTMzNTEyYjA1NDllODdjOGEwZGNmNjgzMWQyNGY0MjIzZDdmMDJjMGNlYmUwZmU4NCJ9."
	"uVJocRIdjOPJ3gal4qP9VXxJo4U8Z1HZpLBYmW_HG6IWnnjWfGnnzNaCZsqnlfx-9ylbetkWs1M1u6X_CkG6CA"
)


class TestBridgeToken(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		reset_signing_key("bridge")

	def test_the_token_is_the_one_that_bridge_makes(self):
		"""Central has no Bridge app, so this fixed token holds the format that both must keep."""
		key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
		private_key = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()
		with (
			patch.object(CentralSSOSettings, "get_signing_key", return_value=(private_key, "central:test")),
			patch.object(CentralSSOSettings, "get_public_key", return_value=key.public_key()),
			patch("central.sso.time.time", return_value=1800000000),
			patch("central.sso.uuid4", return_value=UUID(int=1)),
		):
			token = mint_bridge_token("crm", b'{"action": "deals.mark_paid", "arguments": {}}')

		self.assertEqual(token, TOKEN)

	def test_an_operator_must_create_the_key_and_it_is_not_published(self):
		with self.assertRaises(frappe.ValidationError):
			mint_bridge_token("crm", b"{}")

		published = jwks_document()
		settings = CentralSSOSettings.instance()
		settings.initialize_signing_key("bridge")

		self.assertTrue(mint_bridge_token("crm", b"{}"))
		self.assertEqual(jwks_document(), published)

	def test_the_registry_text_is_in_the_public_key_field(self):
		"""The field description tells an operator to copy this part to the Bridge registry."""
		CentralSSOSettings.instance().initialize_signing_key("bridge")
		settings = CentralSSOSettings.instance()

		raw = settings.get_public_key("bridge").public_bytes(Encoding.Raw, PublicFormat.Raw)
		middle_line = settings.bridge_public_key.splitlines()[1]
		self.assertEqual(middle_line, "MCowBQYDK2VwAyEA" + base64.b64encode(raw).decode())
