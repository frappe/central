import frappe
from frappe.exceptions import FrappeTypeError
from frappe.flow import ToolContext

from central.assistant import page
from central.tests.test_compass_actions import CONSOLE_AGENT, CompassTestCase


class TestCompassPage(CompassTestCase):
	"""The console page and team Compass reads when the user says "this"."""

	def tearDown(self):
		for user in (self.owner, self.viewer, self.stranger):
			frappe.cache.delete_value(page.get_page_key(user))
		super().tearDown()

	def current_page(self, user: str) -> dict:
		return page.current_page(ctx=ToolContext(session_id="test", agent=CONSOLE_AGENT, user=user))

	def test_the_page_gives_the_team_and_server_the_user_can_see(self):
		server = self.make_server()
		frappe.set_user(self.viewer)
		page.set_page(f"/servers/{server}/activity", self.team)

		current = self.current_page(self.viewer)
		self.assertEqual(current["page"], f"/servers/{server}/activity")
		self.assertEqual(current["team"], {"id": self.team, "title": "Compass A"})
		self.assertEqual(current["server"]["resource_id"], server)
		self.assertIn("error", self.current_page(self.stranger))

	def test_another_teams_server_and_team_are_not_given(self):
		other_server = self.make_server(self.other_team)
		frappe.set_user(self.viewer)
		page.set_page(f"/servers/{other_server}", self.other_team)

		current = self.current_page(self.viewer)
		self.assertIsNone(current["team"])
		self.assertIsNone(current["server"])

	def test_a_bad_page_is_refused(self):
		frappe.set_user(self.viewer)
		for path, team in (("servers", None), ("/" + "x" * 200, None), (["/servers"], None), ("/servers", 1)):
			with (
				self.subTest(path=path, team=team),
				self.assertRaises((frappe.ValidationError, FrappeTypeError)),
			):
				page.set_page(path, team)
