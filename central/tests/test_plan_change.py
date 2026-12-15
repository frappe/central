from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import frappe

from central.billing.api import billing_api
from central.infrastructure.doctype.resource_action.resource_action import ResourceAction
from central.infrastructure.doctype.site.plan_change import PlanChange
from central.integrations.servers import observe_server
from central.tests.test_sites import SiteOnAMachine

SHAPE = {"vcpus": 2.0, "memory_megabytes": 4096, "disk_gigabytes": 40}


class PlanChangeCase(SiteOnAMachine):
	"""A site whose server has a resize queued."""

	def setUp(self):
		super().setUp()
		frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": self.team.name,
				"region": self.region.name,
				"title": self.server.name,
				"server": self.server.name,
				"resource_type": "Site",
				"request_key": "request-" + frappe.generate_hash(length=8),
				"request_payload": {"image_tags": {"purpose": "pilot"}, "site": {"product": None}},
			}
		).insert(ignore_permissions=True)
		self.enroll()
		self.enterContext(
			patch("central.integrations.pilot.rename_admin_domain", return_value={"task_id": "task-1"})
		)
		observe_server(self.server)

	def resize(self, server: str | None = None) -> ResourceAction:
		return frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "resize",
				"team": self.team.name,
				"region": self.region.name,
				"title": self.server.name,
				"resource_type": "Server",
				"server": server or self.server.name,
				"request_payload": {"subscription": "subscription-1", "shape": SHAPE},
			}
		).insert(ignore_permissions=True)

	def open_link(self, url: str) -> PlanChange:
		query = dict(parse_qsl(urlsplit(url).query))
		return PlanChange.from_signed_link(query["action"], query["site"], query["_signature"])


class TestPlanChange(PlanChangeCase):
	def test_a_signed_link_opens_its_plan_change(self):
		action = self.resize()

		change = self.open_link(PlanChange(self.site(), action).url)

		self.assertEqual(change.action.name, action.name)
		self.assertEqual(change.site.name, self.site().name)

	def test_a_changed_signature_is_refused(self):
		action = self.resize()

		with self.assertRaises(frappe.PermissionError):
			PlanChange.from_signed_link(action.name, self.site().name, "0" * 128)

	def test_a_link_to_another_servers_resize_is_refused(self):
		action = self.resize(server=self.server.name)
		action.db_set("resource_id", "server-other")

		with self.assertRaises(frappe.PermissionError):
			self.open_link(PlanChange(self.site(), action).url)

	def test_a_reopened_link_keeps_the_size_before_the_resize(self):
		"""The server reports its new size once the resize lands; the page still shows the old one."""
		action = self.resize()
		payload = frappe.parse_json(action.request_payload)
		payload["from_shape"] = {"vcpus": 1.0, "memory_megabytes": 2048, "disk_gigabytes": 25}
		action.db_set({"status": "Succeeded", "request_payload": frappe.as_json(payload)})
		self.server.db_set({"vcpus": 2, "memory_megabytes": 4096, "disk_gigabytes": 40})

		with patch("central.infrastructure.doctype.site.plan_change.is_site_reachable", return_value=False):
			progress = PlanChange(self.site(), action).get_progress()

		self.assertEqual(progress["current_shape"]["vcpus"], 1.0)
		self.assertEqual(progress["shape"]["vcpus"], 2.0)

	def test_the_site_is_ready_only_once_it_answers(self):
		action = self.resize()
		action.db_set("status", "Succeeded")
		change = PlanChange(self.site(), action)

		with patch("central.infrastructure.doctype.site.plan_change.is_site_reachable", return_value=False):
			self.assertEqual(change.get_progress()["step"], "starting")
		with patch("central.infrastructure.doctype.site.plan_change.is_site_reachable", return_value=True):
			self.assertEqual(change.get_progress()["step"], "ready")

	def test_the_page_opens_the_chosen_name_on_the_products_page(self):
		"""The chosen name answers once its route is active, before a sign-in records the rename."""
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "raven",
				"title": "Raven",
				"signup_app": "raven",
				"landing_route": "/raven",
			}
		).insert(ignore_if_duplicate=True)
		site = self.site()
		site.db_set({"subdomain": "acme", "product": product.name})
		with patch(
			"central.infrastructure.doctype.region.region.Region.get_zone",
			return_value=self.region.proxy_domain,
		):
			site.route_subdomain()
		frappe.db.set_value("Site Domain", site.rename_target, "status", "Active")

		with patch("central.infrastructure.doctype.site.plan_change.is_site_reachable", return_value=False):
			progress = PlanChange(self.site(), self.resize()).get_progress()

		self.assertEqual(progress["site"], site.rename_target)
		self.assertEqual(progress["site_url"], f"https://{site.rename_target}/raven")


class TestPilotPlanChange(PlanChangeCase):
	def setUp(self):
		super().setUp()
		self.enterContext(patch.object(billing_api, "_server", return_value=self.server.name))
		self.enterContext(patch.object(billing_api, "_team", return_value=self.team.name))
		# The Pilot token check is the endpoint's edge; the server and team above come from it.
		self.enterContext(patch("central.api.pilot.frappe.get_request_header", return_value="token"))
		self.enterContext(
			patch("central.api.pilot.PilotCredential.verify", return_value=frappe._dict(name="credential"))
		)

	def test_a_trial_site_keeps_the_plan_it_moves_to_and_resizes_nothing(self):
		self.site().db_set(
			{"trial_state": "Active", "trial_ends_on": frappe.utils.add_days(frappe.utils.nowdate(), 5)}
		)
		choices = [{"name": "plan-2vcpu"}]

		with patch("central.signups.trial.Trial.get_plan_choices", return_value=choices):
			result = billing_api.change_plan(plan="plan-2vcpu")
			with self.assertRaisesRegex(frappe.ValidationError, "not available for this site"):
				billing_api.change_plan(plan="plan-8vcpu")

		self.assertFalse(result["queued"])
		self.assertEqual(self.site().conversion_plan, "plan-2vcpu")
		self.assertFalse(
			frappe.db.exists("Resource Action", {"server": self.server.name, "action": "resize"})
		)

	def test_a_queued_change_returns_its_progress_page(self):
		action = self.resize()
		frappe.get_doc(
			{
				"doctype": "Subscription",
				"name": "subscription-1",
				"team": self.team.name,
				"server_id": self.server.name,
				"enabled": 1,
			}
		).db_insert()

		with patch(
			"central.billing.catalog.subscriptions.begin_resize",
			return_value={"queued": True, "resized": True, **action.customer_status()},
		):
			result = billing_api.change_plan(plan="plan-2vcpu")

		self.assertIn("/upgrading?", result["progress_url"])

	def test_plans_with_a_smaller_disk_are_not_offered(self):
		"""A plan change takes the plan's own disk, and a server's disk can't shrink."""
		self.server.db_set({"disk_gigabytes": 25, "plan": None})
		menu = {
			"currency": "USD",
			"plans": {
				"general": [
					{
						"plan": f"plan-{disk}gb",
						"title": f"{disk} GB",
						"rate": 10,
						"includes": [{"resource_type": "Disk", "quantity": disk, "unit": "GB"}],
					}
					for disk in (20, 25, 50)
				]
			},
		}

		with patch("central.billing.api.dashboard.catalog.get_eligible_plans", return_value=menu):
			options = billing_api.get_plan_options()

		self.assertEqual([plan["name"] for plan in options["plans"]], ["plan-25gb", "plan-50gb"])

	def set_product(self, **product_values) -> None:
		"""Put the site in a Raven product with a note on the Pro plan."""
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "raven-plan-notes",
				"title": "Raven",
				"signup_app": "raven",
				"plan_notes": [{"plan": "plan-pro", "note": "Up to 200 users"}],
				**product_values,
			}
		)
		# The menu below is mocked, so its plans are not records.
		product.flags.ignore_links = True
		product.insert()
		self.site().db_set("product", product.name)

	def get_product_plan_options(self, **product_values) -> dict:
		"""The plan list of a server whose site belongs to a Raven product with a note on Pro."""
		self.server.db_set({"disk_gigabytes": 25, "plan": None})
		self.set_product(**product_values)
		menu = {
			"currency": "USD",
			"plans": {
				"general": [
					{
						"plan": name,
						"title": name,
						"rate": 10,
						"includes": [{"resource_type": "Disk", "quantity": 25, "unit": "GB"}],
					}
					for name in ("plan-standard", "plan-pro")
				]
			},
		}

		with patch("central.billing.api.dashboard.catalog.get_eligible_plans", return_value=menu):
			return billing_api.get_plan_options()

	def test_each_plan_carries_the_note_of_the_sites_product(self):
		"""Only the product's noted plans carry a note, and the specs stay."""
		options = self.get_product_plan_options()

		notes = {plan["name"]: plan["note"] for plan in options["plans"]}
		self.assertEqual(notes, {"plan-standard": None, "plan-pro": "Up to 200 users"})
		self.assertTrue(all(plan["subtitle"] for plan in options["plans"]))

	def test_a_product_that_hides_plan_specs_gets_no_subtitles(self):
		options = self.get_product_plan_options(hide_plan_specs=1)

		self.assertEqual([plan["subtitle"] for plan in options["plans"]], ["", ""])

	def get_summary_ai_credits(self) -> dict:
		credits = {"state": "Active", "window": "Total", "cap": 5.0, "spent": 0.0}
		with patch(
			"central.services.doctype.ai_trial_key.ai_trial_key.AITrialKey.get_server_credits",
			return_value=credits,
		):
			return billing_api.get_billing_summary()["ai_credits"]

	def test_the_ai_credit_carries_the_note_of_the_sites_product(self):
		self.set_product(ai_credit_note="Used for AI replies and summaries.")

		self.assertEqual(self.get_summary_ai_credits()["note"], "Used for AI replies and summaries.")

	def test_the_ai_credit_has_no_note_without_a_product(self):
		self.assertIsNone(self.get_summary_ai_credits()["note"])

	def test_the_site_sets_the_cap_of_its_servers_own_ai_key(self):
		with (
			patch(
				"central.services.doctype.ai_trial_key.ai_trial_key.AITrialKey.get_team_key",
				return_value="k1",
			) as get_team_key,
			patch("central.services.api.ai.set_api_key_caps") as set_caps,
		):
			result = billing_api.set_ai_credit_cap(cap=40)

		get_team_key.assert_called_once_with(self.server.name)
		set_caps.assert_called_once_with(team=self.team.name, caps={"k1": 40})
		self.assertEqual(result, {"cap": 40})

	def test_a_key_created_from_the_site_becomes_the_servers_ai_key(self):
		minted = {"name": "k1", "gateway_url": "https://eu.llm.frappe.cloud", "api_key": "gr_secret"}
		with (
			patch("central.services.ai.can_add_server_key", return_value=True),
			patch("central.services.ai.get_bundled_credits", return_value=25),
			patch("central.billing.payments.settlement.require_good_standing"),
			patch("central.services.ai.enable") as enable,
			patch("central.services.ai.create_key", return_value=minted) as create_key,
		):
			result = billing_api.create_ai_key()

		enable.assert_called_once_with(self.team.name)
		team, title, geography, cap = create_key.call_args.args
		# Grove's default geography, and the cap of the plan's AI credits when the site names none.
		self.assertEqual((team, geography, cap), (self.team.name, None, 25))
		self.assertRegex(title, r" \(\w{6}\)$")
		self.assertEqual(
			result, {"gateway_url": "https://eu.llm.frappe.cloud", "api_key": "gr_secret", "cap": 25}
		)
		self.assertEqual(frappe.db.get_value("Virtual Machine", self.server.name, "ai_key"), "k1")

	def test_the_site_reads_the_ai_credits_of_its_servers_plan(self):
		with patch("central.services.ai.get_bundled_credits", return_value=25) as credits:
			result = billing_api.get_bundled_ai_credits()

		credits.assert_called_once_with(frappe.db.get_value("Virtual Machine", self.server.name, "plan"))
		self.assertEqual(result, {"credits": 25})

	def test_a_server_with_a_live_ai_key_takes_no_other(self):
		with (
			patch("central.services.ai.can_add_server_key", return_value=False),
			patch("central.services.ai.create_key") as create_key,
			self.assertRaisesRegex(frappe.ValidationError, "can't take an AI key"),
		):
			billing_api.create_ai_key()

		create_key.assert_not_called()
		self.assertIsNone(frappe.db.get_value("Virtual Machine", self.server.name, "ai_key"))

	def test_the_summary_says_whether_the_site_may_add_an_ai_key(self):
		with patch("central.services.ai.can_add_server_key", return_value=True) as can_add:
			summary = billing_api.get_billing_summary()

		can_add.assert_called_once_with(self.team.name, self.server.name)
		self.assertTrue(summary["can_add_ai_key"])

	def test_a_server_without_a_key_of_its_team_sets_no_cap(self):
		with (
			patch("central.services.api.ai.set_api_key_caps") as set_caps,
			self.assertRaisesRegex(frappe.ValidationError, "no AI key of its own"),
		):
			billing_api.set_ai_credit_cap(cap=40)

		set_caps.assert_not_called()
