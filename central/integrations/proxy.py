from __future__ import annotations

import ipaddress
import socket
import time

import frappe
import httpx
import requests
from atlas_proxy_client import AuthenticatedClient
from atlas_proxy_client.api.domains import delete_domain, patch_domain
from atlas_proxy_client.api.sites import delete_site, patch_site
from atlas_proxy_client.models import AddressUpdate
from atlas_proxy_client.types import Response
from frappe import _

from central.infrastructure.doctype.virtual_machine.firewall import PRIVATE_NETWORK
from central.integrations.limited_request import send_limited_request

PROXY_TIMEOUT = 30
PRE_AUTHORIZE_PATH = "/.well-known/frappe-pre-authorize/"
PRE_AUTHORIZE_TIMEOUT = 10
# The answer is one hostname, which is at most 253 characters.
PRE_AUTHORIZE_REPLY_BYTES = 1024
NAT64 = ipaddress.ip_network("64:ff9b::/96")
# The regional proxy also answers on the Frappe Cloud network, which Central uses on purpose.
FRAPPE_CLOUD_NETWORK = ipaddress.ip_network(PRIVATE_NETWORK)


class ProxyError(frappe.ValidationError):
	"""The regional proxy refused a route change."""


def get_pre_authorized_zone(domain: str) -> str:
	"""The zone of the proxy that answers for `domain` over HTTP. Empty when no proxy answers.

	The request goes to an address that Central resolved and checked, so a second DNS answer
	cannot send it to another host."""
	# One limit for all addresses, so many slow ones cannot hold the worker.
	deadline = time.monotonic() + PRE_AUTHORIZE_TIMEOUT
	for address in _get_allowed_addresses(domain):
		host = f"[{address}]" if address.version == 6 else str(address)
		try:
			response = send_limited_request(
				"GET",
				f"http://{host}{PRE_AUTHORIZE_PATH}",
				headers={"Host": domain},
				timeout=PRE_AUTHORIZE_TIMEOUT,
				total_seconds=deadline - time.monotonic(),
				maximum_bytes=PRE_AUTHORIZE_REPLY_BYTES,
			)
		except requests.Timeout:
			return ""
		# A refused or unreachable address fails at once, so the next one is tried.
		except requests.ConnectionError:
			continue
		except requests.RequestException:
			return ""

		if response.status_code != 200:
			return ""
		return response.text.strip().lower()

	return ""


def _get_allowed_addresses(domain: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
	"""Every address of `domain`. Empty when the name does not resolve or any address is not allowed."""
	try:
		answer = socket.getaddrinfo(domain, 80, type=socket.SOCK_STREAM)
	except (socket.gaierror, UnicodeError):
		return []

	addresses = list(dict.fromkeys(ipaddress.ip_address(entry[4][0]) for entry in answer))
	# A customer's DNS must not bring a request from Central to its own network.
	if not all(_is_allowed(address) for address in addresses):
		return []
	return addresses


def _is_allowed(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
	"""True for a public address, or an address on the Frappe Cloud network."""
	if address in FRAPPE_CLOUD_NETWORK:
		return True
	# A NAT64 gateway connects to the IPv4 address in the last 32 bits, so check that address.
	if address in NAT64:
		address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
	return address.is_global and not address.is_multicast


class ProxyClient:
	"""Site and custom-domain routes on one regional proxy cluster."""

	def __init__(self, base_url: str, token: str):
		self.base_url = base_url
		self.token = token

	def set_site(self, name: str, address: str) -> None:
		"""Route the site label `name` to an IPv6 address."""
		with self.get_client() as client:
			response = patch_site.sync_detailed(name, client=client, body=AddressUpdate(address=address))
		self.check(response)

	def delete_site(self, name: str) -> None:
		"""Remove the site route. The proxy succeeds when the route is already absent."""
		with self.get_client() as client:
			response = delete_site.sync_detailed(name, client=client)
		self.check(response)

	def set_domain(self, domain: str, address: str) -> None:
		"""Route the custom domain to an IPv6 address."""
		with self.get_client() as client:
			response = patch_domain.sync_detailed(domain, client=client, body=AddressUpdate(address=address))
		self.check(response)

	def delete_domain(self, domain: str) -> None:
		"""Remove the custom-domain route. The proxy succeeds when the route is already absent."""
		with self.get_client() as client:
			response = delete_domain.sync_detailed(domain, client=client)
		self.check(response)

	def get_client(self) -> AuthenticatedClient:
		return AuthenticatedClient(
			base_url=self.base_url, token=self.token, timeout=httpx.Timeout(PROXY_TIMEOUT)
		)

	def check(self, response: Response) -> None:
		if response.status_code >= 300:
			message = response.content.decode(errors="replace")[:500]
			raise ProxyError(
				_("Proxy {0} returned HTTP {1}: {2}").format(
					self.base_url, int(response.status_code), message
				)
			)
