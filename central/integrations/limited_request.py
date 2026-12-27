from __future__ import annotations

import socket
import threading
import time
from contextlib import suppress

import requests
from frappe import _
from requests.adapters import HTTPAdapter

CHUNK_BYTES = 64 * 1024


class ReplyTooLarge(requests.RequestException):
	"""A server sent a larger reply than the caller accepts."""


def send_limited_request(
	method: str, url: str, *, total_seconds: float, maximum_bytes: int | None, **arguments
) -> requests.Response:
	"""Send one request to a host that a customer controls, and read its reply within limits.

	A decompressed body above `maximum_bytes` raises ReplyTooLarge. With 0, the body is not read. With
	None, it is an open stream that the caller reads and closes. `total_seconds` covers the headers and
	the body, except the body of a stream, and raises ReadTimeout. A redirect is never followed, so a
	token reaches only the host in `url`."""
	with _LimitedSession(total_seconds) as session:
		try:
			response = session.request(method, url, stream=True, allow_redirects=False, **arguments)
			if maximum_bytes is not None:
				with response:
					# requests has no public way to set the body that `text` and `json` use.
					response._content = _read_body(response, maximum_bytes)
		except Exception as error:
			if not session.is_expired:
				raise
			raise requests.ReadTimeout(f"No complete reply in {total_seconds} seconds.") from error

		# The end of a socket that was shut down can also look like the end of the reply.
		if session.is_expired:
			response.close()
			raise requests.ReadTimeout(f"No complete reply in {total_seconds} seconds.")

	return response


def _read_body(response: requests.Response, maximum_bytes: int) -> bytes:
	body = bytearray()
	if maximum_bytes == 0:
		return b""

	for chunk in response.iter_content(CHUNK_BYTES):
		body += chunk
		if len(body) > maximum_bytes:
			raise ReplyTooLarge(_("The reply is larger than {0} bytes.").format(maximum_bytes))

	return bytes(body)


class _LimitedSession(requests.Session):
	"""A session for one request that ends after `total_seconds`."""

	def __init__(self, total_seconds: float) -> None:
		super().__init__()
		self.adapter = _DeadlineAdapter(total_seconds)
		self.mount("http://", self.adapter)
		self.mount("https://", self.adapter)

	@property
	def is_expired(self) -> bool:
		return time.monotonic() >= self.adapter.deadline

	def get_redirect_target(self, resp: requests.Response) -> None:
		"""requests reads the whole body of a redirect, also one that it does not follow. No target
		means no such read."""


class _DeadlineAdapter(HTTPAdapter):
	"""Shuts the connection down at the deadline. The timeout of requests is not enough: it starts
	again with each byte that arrives."""

	def __init__(self, total_seconds: float) -> None:
		super().__init__()
		self.deadline = time.monotonic() + total_seconds
		self.timer: threading.Timer | None = None

	def get_connection_with_tls_context(self, *args, **kwargs):
		pool = super().get_connection_with_tls_context(*args, **kwargs)
		adapter = self

		class DeadlineConnection(pool.ConnectionCls):
			def connect(self) -> None:
				super().connect()
				adapter.shut_down_at_deadline(self.sock)

		pool.ConnectionCls = DeadlineConnection
		return pool

	def shut_down_at_deadline(self, connection: socket.socket) -> None:
		def shut_down() -> None:
			with suppress(OSError):
				connection.shutdown(socket.SHUT_RDWR)

		self.timer = threading.Timer(max(0, self.deadline - time.monotonic()), shut_down)
		self.timer.daemon = True
		self.timer.start()

	def close(self) -> None:
		if self.timer:
			self.timer.cancel()
		super().close()
