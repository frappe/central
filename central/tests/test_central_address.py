import socket
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from central.integrations.central_address import get_central_address

ADDRESS = "central.integrations.central_address"
LOOKUP = f"{ADDRESS}.socket.getaddrinfo"


def dns_answer(*addresses: str) -> list[tuple]:
	return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in addresses]


class TestCentralAddress(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.cache.delete_keys("central-public-addresses")
		self.addCleanup(frappe.cache.delete_keys, "central-public-addresses")
		self.enterContext(patch(f"{ADDRESS}.central_url", return_value="https://central.example.test"))

	def test_every_public_address_is_sent_once(self):
		with patch(LOOKUP, return_value=dns_answer("104.18.0.2", "104.18.0.1", "104.18.0.2")):
			address = get_central_address()

		self.assertEqual(address, {"host": "central.example.test", "ipv4": ["104.18.0.1", "104.18.0.2"]})

	def test_a_private_address_is_not_sent(self):
		with patch(LOOKUP, return_value=dns_answer("127.0.0.1", "10.0.0.5")):
			self.assertIsNone(get_central_address())

	def test_the_addresses_stay_in_the_cache_but_an_empty_answer_does_not(self):
		with patch(
			LOOKUP, side_effect=[OSError("no DNS"), dns_answer("104.18.0.1"), dns_answer("104.18.0.9")]
		):
			answers = [get_central_address() for _ in range(3)]

		self.assertIsNone(answers[0])
		self.assertEqual(answers[1]["ipv4"], ["104.18.0.1"])
		self.assertEqual(answers[2]["ipv4"], ["104.18.0.1"])
