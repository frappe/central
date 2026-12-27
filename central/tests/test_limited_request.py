import gzip
import time
from collections.abc import Callable
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch

import requests
from frappe.tests import IntegrationTestCase

from central.integrations import pilot
from central.integrations.limited_request import ReplyTooLarge, send_limited_request

LIMIT = 100 * 1024
ENDLESS_BYTES = 50 * 1024 * 1024


class TestLimitedRequest(IntegrationTestCase):
	"""Each test talks to a real local server, because the limits act on the socket."""

	def serve(self, reply: Callable[[BaseHTTPRequestHandler], None]) -> str:
		test = self
		self.requests = []
		self.sent_bytes = 0

		class Handler(BaseHTTPRequestHandler):
			def do_GET(self) -> None:
				test.requests.append(self.path)
				# The client hangs up when a limit is reached.
				with suppress(OSError):
					reply(self)

			def log_message(self, *args) -> None:
				pass

		server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
		self.addCleanup(server.server_close)
		self.addCleanup(server.shutdown)
		Thread(target=server.serve_forever, daemon=True).start()
		return f"http://127.0.0.1:{server.server_port}"

	def send(self, url: str, total_seconds: float = 10, maximum_bytes: int | None = LIMIT):
		return send_limited_request(
			"GET", url, timeout=5, total_seconds=total_seconds, maximum_bytes=maximum_bytes
		)

	def send_endless_body(self, handler: BaseHTTPRequestHandler) -> None:
		while self.sent_bytes < ENDLESS_BYTES:
			self.sent_bytes += handler.wfile.write(b"x" * 64 * 1024)

	def test_a_reply_within_the_limits_is_whole(self) -> None:
		def reply(handler):
			body = gzip.compress(b'{"rows": "' + b"x" * (LIMIT - 12) + b'"}')
			handler.send_response(200)
			handler.send_header("Content-Encoding", "gzip")
			handler.send_header("Content-Length", str(len(body)))
			handler.end_headers()
			handler.wfile.write(body)

		response = self.send(self.serve(reply))

		self.assertEqual(len(response.content), LIMIT)
		self.assertEqual(len(response.json()["rows"]), LIMIT - 12)

	def test_a_reply_above_the_size_limit_is_refused(self) -> None:
		def endless(handler):
			handler.send_response(200)
			handler.end_headers()
			self.send_endless_body(handler)

		def compressed(handler):
			handler.send_response(200)
			handler.send_header("Content-Encoding", "gzip")
			handler.end_headers()
			handler.wfile.write(gzip.compress(b"x" * LIMIT * 50))

		for reply in (endless, compressed):
			with self.subTest(reply.__name__), self.assertRaises(ReplyTooLarge):
				self.send(self.serve(reply))
			self.assertLess(self.sent_bytes, ENDLESS_BYTES)

	def test_a_reply_that_arrives_too_slowly_is_refused(self) -> None:
		def slow_headers(handler):
			handler.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
			for _ in range(50):
				handler.wfile.write(b"x")
				time.sleep(0.1)

		def slow_body(handler):
			handler.send_response(200)
			handler.end_headers()
			for _ in range(50):
				handler.wfile.write(b"x")
				time.sleep(0.1)

		for reply in (slow_headers, slow_body):
			url = self.serve(reply)
			started = time.monotonic()
			with self.subTest(reply.__name__), self.assertRaises(requests.Timeout):
				self.send(url, total_seconds=0.5)
			self.assertLess(time.monotonic() - started, 2)

	def test_a_redirect_is_not_followed_and_its_body_is_limited(self) -> None:
		def redirect(handler):
			handler.send_response(302)
			handler.send_header("Location", "/other")
			handler.end_headers()
			self.send_endless_body(handler)

		url = self.serve(redirect)
		with self.assertRaises(ReplyTooLarge):
			self.send(url)
		self.assertEqual(self.send(url, maximum_bytes=0).status_code, 302)

		self.assertEqual(self.requests, ["/", "/"])
		self.assertLess(self.sent_bytes, ENDLESS_BYTES)

	def test_a_stream_has_no_limit_after_its_headers(self) -> None:
		def download(handler):
			handler.send_response(200)
			handler.send_header("Content-Length", str(LIMIT * 3))
			handler.end_headers()
			for _ in range(3):
				handler.wfile.write(b"x" * LIMIT)
				time.sleep(0.3)

		with self.send(self.serve(download), total_seconds=0.5, maximum_bytes=None) as response:
			self.assertEqual(sum(len(chunk) for chunk in response.iter_content(1024)), LIMIT * 3)

	def test_a_health_check_reads_only_the_status(self) -> None:
		def endless(handler):
			handler.send_response(200)
			handler.end_headers()
			self.send_endless_body(handler)

		url = self.serve(endless)

		self.assertTrue(pilot.is_pilot_reachable(url))
		self.assertFalse(pilot.is_site_reachable(url))
		self.assertLess(self.sent_bytes, ENDLESS_BYTES)

	def test_a_site_that_answers_the_ping_is_reachable(self) -> None:
		def pong(handler):
			handler.send_response(200)
			handler.end_headers()
			handler.wfile.write(b'{"message":"pong"}')

		self.assertTrue(pilot.is_site_reachable(self.serve(pong)))

	def test_a_pilot_read_is_limited_and_a_backup_download_is_not(self) -> None:
		def large(handler):
			handler.send_response(200)
			handler.end_headers()
			for _ in range(6):
				handler.wfile.write(b"x" * 1024 * 1024)

		self.enterContext(patch.object(pilot, "_expected_gateway_url", return_value=self.serve(large)))
		self.enterContext(patch.object(pilot, "mint_bench_api_token", return_value="token"))
		self.enterContext(patch.object(pilot.frappe, "get_doc"))
		self.enterContext(patch.object(pilot.frappe.db, "get_value", return_value="pilot-1"))

		with self.assertRaises(ReplyTooLarge):
			pilot.read_pilot("server", "/api/v1/tasks")
		with self.assertRaises(ReplyTooLarge):
			pilot.open_site_backup_file("server", ["site"], "20261201", "config.json", stream=False)
		with pilot.open_site_backup_file("server", ["site"], "20261201", "files.tar") as response:
			self.assertEqual(sum(len(chunk) for chunk in response.iter_content(65536)), 6 * 1024 * 1024)
