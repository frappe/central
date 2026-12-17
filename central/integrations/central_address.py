from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

import frappe

from central.sso import central_url

CACHE_SECONDS = 60 * 60


def get_central_address() -> dict | None:
	"""Central's host name and its public IPv4 addresses, or None when it has none. A new server uses
	them to call Central before its own DNS works."""
	host = urlsplit(central_url()).hostname
	key = f"central-public-addresses:{host}"
	addresses = frappe.cache.get_value(key)
	if not addresses:
		addresses = find_public_addresses(host)
		if addresses:
			frappe.cache.set_value(key, addresses, expires_in_sec=CACHE_SECONDS)

	return {"host": host, "ipv4": addresses} if addresses else None


def find_public_addresses(host: str) -> list[str]:
	"""Every public IPv4 address in DNS. Skips a private one, such as from this host's own hosts file."""
	try:
		answers = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
	except OSError:
		return []

	addresses = {answer[4][0] for answer in answers}
	return sorted(address for address in addresses if ipaddress.ip_address(address).is_global)
