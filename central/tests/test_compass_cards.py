from central.assistant import actions, agents
from central.tests.test_compass_actions import CompassTestCase

CONSOLE_AGENT = agents.ASSISTANT_FLOW_AGENT


class TestCompassCards(CompassTestCase):
	"""The Approve card and what list_actions offers, built from the database."""

	def test_describe_action_names_the_server_and_the_team(self):
		server = self.make_server(title="E2E Server")
		card = actions.describe_action(
			{
				"operation": "Restart server",
				"arguments": {"resource_id": server, "team": self.other_team, "title": "Fake title"},
			}
		)

		self.assertEqual(
			card,
			"Restart server on server E2E Server in team Compass A. "
			"The server restarts and is unreachable for about a minute.",
		)
		self.assertNotIn("Fake title", card)
		self.assertNotIn(self.other_team, card)

		rename = actions.describe_action(
			{"operation": "Rename server", "arguments": {"resource_id": server, "title": "web-2"}}
		)
		self.assertTrue(rename.startswith("Rename server on server E2E Server in team Compass A."))
		self.assertTrue(rename.endswith("Name: web-2"))
