import frappe
from frappe.flow import ToolContext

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

	def test_the_resize_card_shows_the_new_plan_and_its_price(self):
		server = self.make_subscribed_server()
		get_server_plans = self.offer_plans()

		self.assertEqual(
			self.resize_card({"resource_id": server, "plan": "plan-4"}),
			"Resize server on server E2E Server in team Compass A. A running server stops and starts "
			"again on the new plan, and the bill changes. From 2 vCPU and 4 GiB memory to plan Standard 4: "
			"4 vCPU and 8 GiB memory, USD 40.00 (Monthly).",
		)
		# The price is the one for the server's region, which is what the resize charges.
		region = frappe.db.get_value("Virtual Machine", server, "region")
		self.assertTrue(region)
		self.assertEqual(get_server_plans.call_args.kwargs["cluster"], region)

	def test_the_resize_card_refuses_a_plan_that_changes_the_disk(self):
		server = self.make_subscribed_server()

		for disk_gigabytes in (40, 160):
			with self.subTest(disk_gigabytes=disk_gigabytes):
				self.offer_plans(disk_gigabytes=disk_gigabytes)
				card = self.resize_card({"resource_id": server, "plan": "plan-4"})
				self.assertTrue(card.startswith("Compass cannot make this change:"), card)
				self.assertIn("changes the disk size", card)

	def test_the_resize_card_refuses_what_compass_must_not_do(self):
		server = self.make_subscribed_server()
		trial_server = self.make_server()
		self.offer_plans()

		for arguments, reason in (
			({"resource_id": server}, "Name the plan"),
			({"resource_id": server, "plan": "plan-64"}, "is not offered"),
			({"resource_id": trial_server, "plan": "plan-4"}, "on a trial"),
			(
				{"resource_id": server, "plan": "plan-4", "disk_gigabytes": 500},
				"Change the disk size",
			),
			(
				{"resource_id": server, "includes": "[]", "sub_category": "x"},
				"Change the disk size",
			),
		):
			with self.subTest(arguments=arguments):
				card = self.resize_card(arguments)
				self.assertTrue(card.startswith("Compass cannot make this change:"), card)
				self.assertIn(reason, card)
				self.assertTrue(card.endswith("Deny this request."), card)

	def test_list_actions_hides_the_blocked_resize_arguments(self):
		self.turn_on()
		frappe.set_user(self.owner)
		ctx = ToolContext(session_id="test", agent=CONSOLE_AGENT, user=self.owner)

		resize = next(
			action
			for action in actions.list_actions(team=self.team, ctx=ctx)
			if action["operation"] == "Resize server"
		)
		self.assertEqual(set(resize["arguments"]), {"team", "resource_id", "plan"})

	def test_the_automatic_snapshots_card_takes_only_true_or_false(self):
		server = self.make_server()

		def card(arguments: dict) -> str:
			return actions.describe_action(
				{
					"operation": "Set automatic snapshots",
					"arguments": {"resource_id": server, **arguments},
				}
			)

		for enabled, state in ((True, "On"), (1, "On"), (False, "Off"), (0, "Off")):
			with self.subTest(enabled=enabled):
				self.assertTrue(card({"enabled": enabled}).endswith(f"Daily snapshots: {state}."))
		self.assertTrue(card({}).endswith("Daily snapshots: On."))

		# The endpoint's cint reads the text "true" as off, so text is refused, not guessed.
		for enabled in ("true", "1", "off", None, 2):
			with self.subTest(enabled=enabled):
				self.assertIn("Say whether to turn daily snapshots on or off.", card({"enabled": enabled}))
