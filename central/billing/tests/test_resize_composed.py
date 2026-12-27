# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Resize a composed config: changed-event re-lock at current rates (#82)."""

from unittest.mock import patch

import frappe
from frappe.utils import get_first_day, get_last_day, nowdate

from central.billing.api.admin.catalog import update_component_rate
from central.billing.catalog import subscriptions
from central.billing.catalog.pricing import set_catalog_rate
from central.billing.revenue.invoicing import generate_team_invoice
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import (
	complete_billing_profile,
	ensure_atlas_instance,
	ensure_team,
	give_team_a_card,
	make_plan,
	run_enqueued_inline,
	set_team_tier,
)
from central.errors import AtlasConnectionError
from central.integrations.resource_actions import _process_locked

TEAM = "team-resize"
CLUSTER = "ap-south-1"
SMALL = [
	{"resource_type": "Compute", "quantity": 2, "unit": "vCPU"},
	{"resource_type": "Memory", "quantity": 8, "unit": "GB"},
	{"resource_type": "Disk", "quantity": 40, "unit": "GB"},
]  # General ratio 4: 2*500 + 8*250 + 40*10 = 3400
BIG = [
	{"resource_type": "Compute", "quantity": 4, "unit": "vCPU"},
	{"resource_type": "Memory", "quantity": 16, "unit": "GB"},
	{"resource_type": "Disk", "quantity": 40, "unit": "GB"},
]  # General ratio 4: 4*500 + 16*250 + 40*10 = 6400 (at base card)


def _ensure_tier_level(name):
	"""A linkable Trust Tier Level so set_team_tier's pin resolves. Money caps come
	from set_team_tier's override, so the threshold here is just a placeholder."""
	if not frappe.db.exists("Trust Tier Level", name):
		frappe.get_doc(
			{
				"doctype": "Trust Tier Level",
				"__newname": name,
				"tier": name,
				"sequence": 1,
				"is_default": 0,
				"max_resource_count": 50,
				"min_paid_invoices": 0,
				"thresholds": [{"currency": "INR", "max_spend": 100000, "min_cumulative_paid": 0}],
			}
		).insert(ignore_permissions=True)


class TestResizeComposed(IntegrationTestCase):
	def setUp(self):
		ensure_atlas_instance(CLUSTER)
		ensure_team(TEAM)
		complete_billing_profile(TEAM, currency="INR")
		give_team_a_card(TEAM)
		_ensure_tier_level("t1")
		set_team_tier(TEAM, max_spend=1_000_000)
		for resource_type, rate in (("Compute", 500), ("Memory", 250), ("Disk", 10)):
			set_catalog_rate("Resource Type", resource_type, "INR", rate)
		for name in frappe.get_all("Subscription", filters={"team": TEAM}, pluck="name"):
			frappe.db.delete("Subscription Change", {"subscription": name})
			frappe.delete_doc("Subscription", name, force=True)
		frappe.db.delete("Invoice", {"team": TEAM})
		# A pending action holds a part of the spending limit.
		frappe.db.delete("Resource Action", {"team": TEAM})

		def record_resize(server, shape, _plan):
			# Like the real resize, which records the region's report on the server it was given.
			frappe.db.set_value("Virtual Machine", server.name, shape)
			server.reload()

		self.resize_server = self.enterContext(
			patch("central.integrations.servers.resize_server", side_effect=record_resize)
		)

	def _ready(self, sub):
		"""Mark a subscription's VM Stopped — the state a resize requires (Firecracker
		can't reconfigure a running machine). Returns the server id."""
		server = frappe.db.get_value("Subscription", sub, "server_id")
		frappe.db.set_value("Virtual Machine", server, {"status": "Stopped", "atlas_vm_id": "vm-resize-test"})
		return server

	def _segments(self, sub):
		return frappe.get_all(
			"Subscription Change",
			filters={"subscription": sub, "change_type": ["in", ["Created", "Plan Changed"]]},
			fields=["change_type", "locked_rate", "new_value"],
			order_by="effective_at asc, creation asc",
		)

	def _provision(self, includes=None, start_date=None):
		return subscriptions.provision_composed_subscription(
			TEAM, CLUSTER, includes or SMALL, "General", start_date=start_date
		)["subscription"]

	def test_preset_plus_disk_rate_adds_only_the_extra_disk(self):
		"""Growing a preset's disk keeps the bundle price and adds the disk rate for the GB
		beyond the plan's own disk, instead of dropping to the cheaper a-la-carte total."""
		plan = make_plan(
			"resize-preset-rate",
			rates=[{"cluster": "", "currency": "INR", "rate": 5000}],
			includes=[
				{"resource_type": "Compute", "quantity": 2, "unit": "vCPU"},
				{"resource_type": "Memory", "quantity": 8, "unit": "GB"},
				{"resource_type": "Disk", "quantity": 40, "unit": "GB"},
			],
			sub_category="General",
		)
		sub = subscriptions.provision_subscription(TEAM, CLUSTER, plan)["subscription"]
		doc = frappe.get_doc("Subscription", sub)

		# 5000 bundle + (80 - 40) GB * 10/GB = 5400 (the a-la-carte total would be only 3800).
		self.assertEqual(subscriptions._preset_plus_disk_rate(doc, plan, 80), 5400)
		# No growth beyond the plan's own disk keeps the plain bundle price.
		self.assertEqual(subscriptions._preset_plus_disk_rate(doc, plan, 40), 5000)

	def test_resize_relocks_at_current_rates_old_row_untouched(self):
		sub = self._provision()
		self._ready(sub)
		frappe.set_user("Administrator")
		update_component_rate("Compute", "INR", 900)  # rate card moves
		subscriptions.resize_composed_subscription(sub, BIG, "General")

		segments = self._segments(sub)
		self.assertEqual(len(segments), 2)
		# Old segment keeps its locked rate (grandfathered, unaltered).
		self.assertEqual(segments[0].change_type, "Created")
		self.assertEqual(segments[0].locked_rate, 3400)
		# New segment is re-resolved at the CURRENT card: 4*900 + 16*250 + 40*10 = 8000.
		self.assertEqual(segments[1].change_type, "Plan Changed")
		self.assertEqual(segments[1].locked_rate, 8000)
		self.assertEqual(segments[1].new_value, "Custom: 4 vCPU · 16 GB RAM · 40 GB disk")

	def test_resize_invoice_has_two_prorated_segments(self):
		# Mid-month, so the opening segment starts at midnight on the 1st. On the 1st itself
		# a subscription that starts today opens at the current time instead.
		with self.freeze_time("2026-07-20 10:00:00"):
			start = get_first_day(nowdate())
			sub = self._provision(start_date=str(start))
			# Author the resize re-lock as a mid-month Plan Changed segment, since resize
			# stamps now_datetime() (segment authoring is covered by test_resize_relocks…).
			# Bills Created [1..15] + resize [15..].
			mid = frappe.utils.add_days(start, 14)
			frappe.get_doc(
				{
					"doctype": "Subscription Change",
					"subscription": sub,
					"change_type": "Plan Changed",
					"new_value": "Custom: 4 vCPU · 16 GB RAM · 40 GB disk",
					"locked_rate": 6400,
					"currency": "INR",
					"effective_at": f"{mid} 00:00:00",
				}
			).insert(ignore_permissions=True)
			invoice = generate_team_invoice(TEAM, str(start), str(get_last_day(nowdate())))

		doc = frappe.get_doc("Invoice", invoice)
		self.assertEqual(len(doc.items), 2)
		self.assertEqual({line.rate for line in doc.items}, {3400, 6400})

	def test_resize_to_identical_composition_is_noop(self):
		sub = self._provision()
		subscriptions.resize_composed_subscription(sub, SMALL, "General")
		# Only the opening Created segment — no Plan Changed event.
		self.assertEqual(len(self._segments(sub)), 1)

	def test_off_ratio_resize_rejected(self):
		sub = self._provision()
		bad = [
			{"resource_type": "Compute", "quantity": 4, "unit": "vCPU"},
			{"resource_type": "Memory", "quantity": 8, "unit": "GB"},  # General needs 16
			{"resource_type": "Disk", "quantity": 40, "unit": "GB"},
		]
		with self.assertRaises(frappe.ValidationError):
			subscriptions.resize_composed_subscription(sub, bad, "General")
		self.assertEqual(len(self._segments(sub)), 1)  # nothing appended

	def test_over_headroom_resize_rejected(self):
		sub = self._provision()
		set_team_tier(TEAM, max_spend=4000)  # cap below the BIG config (6400)
		with self.assertRaises(frappe.ValidationError):
			subscriptions.resize_composed_subscription(sub, BIG, "General")
		self.assertEqual(len(self._segments(sub)), 1)

	def test_over_headroom_preset_resize_rejected(self):
		# Parity with the composed guard above: a preset target must hit the cap too, so a
		# resize onto a pricier bundle can't slip past trust-tier headroom.
		sub = self._provision()
		self._ready(sub)
		set_team_tier(TEAM, max_spend=4000)
		plan = make_plan("over-headroom", rates=[{"cluster": "", "currency": "INR", "rate": 5000}])
		with self.assertRaises(frappe.ValidationError):
			subscriptions.resize_to_plan(sub, plan)
		self.assertEqual(len(self._segments(sub)), 1)  # no new segment opened

	def test_resize_records_nothing_on_cancelled(self):
		sub = self._provision()
		subscriptions.cancel_subscription(sub)
		result = subscriptions.resize_composed_subscription(sub, BIG, "General")
		self.assertIsNone(result)
		self.assertEqual(len(self._segments(sub)), 1)

	def test_resize_records_nothing_on_terminated(self):
		sub = self._provision()
		server = frappe.db.get_value("Subscription", sub, "server_id")
		frappe.db.set_value("Virtual Machine", server, "status", "Terminated")
		result = subscriptions.resize_composed_subscription(sub, BIG, "General")
		self.assertIsNone(result)
		self.assertEqual(len(self._segments(sub)), 1)

	def test_a_server_between_states_keeps_its_price(self):
		"""The region still runs the old size, so a new price alone would bill the wrong server."""
		sub = self._provision()
		server = self._ready(sub)
		for status in ("Failed", "Provisioning"):
			with self.subTest(status=status):
				frappe.db.set_value("Virtual Machine", server, "status", status)
				with self.assertRaisesRegex(frappe.ValidationError, "running, paused or stopped"):
					subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
				self.assertEqual(len(self._segments(sub)), 1)
				self.assertFalse(frappe.db.exists("Resource Action", {"team": TEAM}))

	def test_composed_resize_relocks_running_subscription(self):
		sub = self._provision()
		server = frappe.db.get_value("Subscription", sub, "server_id")
		frappe.db.set_value("Virtual Machine", server, "status", "Running")
		subscriptions.resize_composed_subscription(sub, BIG, "General")
		self.assertEqual(len(self._segments(sub)), 2)  # re-priced

	def test_resize_rejects_disk_shrink_without_touching_vm(self):
		sub = self._provision()  # SMALL — 40 GB disk
		server = self._ready(sub)
		frappe.db.set_value("Virtual Machine", server, "disk_gigabytes", 100)  # server grew to 100 GB
		with self.assertRaisesRegex(frappe.ValidationError, "Disk can't shrink"):
			subscriptions.begin_resize(sub, includes=BIG, sub_category="General")  # BIG is 40 GB < 100
		self.assertEqual(len(self._segments(sub)), 1)  # no re-price

	def test_resize_to_preset_plan_relocks(self):
		sub = self._provision()
		self._ready(sub)
		plan = make_plan("resize-target", rates=[{"cluster": "", "currency": "INR", "rate": 1500}])
		subscriptions.resize_to_plan(sub, plan)
		doc = frappe.get_doc("Subscription", sub)
		self.assertEqual((doc.pricing_mode, doc.plan), ("Preset", plan))
		self.assertEqual(self._segments(sub)[-1].locked_rate, 1500)

	def test_slide_off_preset_opens_composed_segment(self):
		plan = make_plan("preset-slide", rates=[{"cluster": "", "currency": "INR", "rate": 1500}])
		sub = subscriptions.create_subscription(TEAM, CLUSTER, plan=plan).name
		self._ready(sub)
		subscriptions.resize_composed_subscription(sub, SMALL, "General")
		doc = frappe.get_doc("Subscription", sub)
		self.assertEqual(doc.pricing_mode, "Composed")
		self.assertIsNone(doc.plan)
		segments = self._segments(sub)
		self.assertEqual(len(segments), 2)
		self.assertEqual(segments[0].locked_rate, 1500)  # preset segment closed
		self.assertEqual(segments[1].locked_rate, 3400)  # composed (no bundle discount)

	def test_pick_preset_from_composed_drops_composition(self):
		sub = self._provision()
		plan = make_plan("preset-pick", rates=[{"cluster": "", "currency": "INR", "rate": 1500}])
		subscriptions.change_plan(sub, plan)
		doc = frappe.get_doc("Subscription", sub)
		self.assertEqual(doc.pricing_mode, "Preset")
		self.assertEqual(doc.plan, plan)
		self.assertEqual(len(doc.includes), 0)
		segments = self._segments(sub)
		self.assertEqual(segments[-1].locked_rate, 1500)

	# --- begin_resize: the async front door (#84) --------------------------------

	def test_begin_resize_creates_a_durable_action(self):
		sub = self._provision()
		server = self._ready(sub)
		frappe.db.set_value(
			"Virtual Machine", server, {"vcpus": 1, "memory_megabytes": 2048, "disk_gigabytes": 20}
		)
		with patch("frappe.enqueue") as enqueue:
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
		self.assertTrue(result["queued"])
		self.assertTrue(result["resized"])
		self.assertEqual(result["status"], "Queued")
		enqueue.assert_called_once()
		self.resize_server.assert_not_called()
		self.assertEqual(
			frappe.db.get_value("Resource Action", result["action"], ["action", "resource_id"]),
			("resize", server),
		)
		self.assertEqual(len(self._segments(sub)), 1)  # billing re-locks only in the job
		# The size before the resize stays on the action for its progress page.
		configuration = frappe.get_doc("Resource Action", result["action"]).get_resize_configuration()
		self.assertEqual(configuration.from_plan, frappe.db.get_value("Virtual Machine", server, "plan"))
		self.assertEqual(
			configuration.from_shape.model_dump(),
			{"vcpus": 1.0, "memory_megabytes": 2048, "disk_gigabytes": 20},
		)

	def test_begin_resize_job_reshapes_then_relocks(self):
		sub = self._provision()
		self._ready(sub)
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
		self.resize_server.assert_called_once()
		self.assertEqual(frappe.db.get_value("Resource Action", result["action"], "status"), "Succeeded")
		self.assertEqual(len(self._segments(sub)), 2)  # re-priced once the job landed

	def test_begin_resize_onto_a_preset_with_a_larger_disk(self):
		"""A preset's CPU and memory pass even off the profile ratio, since the preset sells them.
		The preset's transfer allowance stays on the composed shape."""
		sub = self._provision()
		self._ready(sub)
		plan = make_plan(
			"resize-preset-off-ratio",
			rates=[{"cluster": "", "currency": "INR", "rate": 5000}],
			includes=[
				{"resource_type": "Compute", "quantity": 6, "unit": "vCPU"},
				{"resource_type": "Memory", "quantity": 6, "unit": "GB"},
				{"resource_type": "Disk", "quantity": 40, "unit": "GB"},
				{"resource_type": "Transfer", "quantity": 200, "unit": "GB"},
			],
			sub_category="General",
		)

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			subscriptions.begin_resize(sub, plan=plan, disk_gigabytes=80)

		self.resize_server.assert_called_once()
		doc = frappe.get_doc("Subscription", sub)
		self.assertEqual(doc.pricing_mode, "Composed")
		self.assertIsNone(frappe.db.get_value("Virtual Machine", doc.server_id, "plan"))
		self.assertEqual(
			{row.resource_type: row.quantity for row in doc.includes},
			{"Compute": 6, "Memory": 6, "Disk": 80, "Transfer": 200},
		)

	def test_begin_resize_onto_a_preset_keeping_the_current_disk(self):
		"""The console sends the current disk on a plain plan change. A plan with a larger disk
		then resizes CPU and memory only, and keeps its transfer allowance."""
		sub = self._provision()
		self._ready(sub)
		plan = make_plan(
			"resize-preset-keep-disk",
			rates=[{"cluster": "", "currency": "INR", "rate": 5000}],
			includes=[
				{"resource_type": "Compute", "quantity": 4, "unit": "vCPU"},
				{"resource_type": "Memory", "quantity": 16, "unit": "GB"},
				{"resource_type": "Disk", "quantity": 80, "unit": "GB"},
				{"resource_type": "Transfer", "quantity": 400, "unit": "GB"},
			],
			sub_category="General",
		)

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			result = subscriptions.begin_resize(sub, plan=plan, disk_gigabytes=40)

		self.assertTrue(result["queued"])
		self.resize_server.assert_called_once()
		self.assertEqual(
			{row.resource_type: row.quantity for row in frappe.get_doc("Subscription", sub).includes},
			{"Compute": 4, "Memory": 16, "Disk": 40, "Transfer": 400},
		)

	def _profileless_preset(self) -> str:
		"""A preset subscription on a plan without an optimisation profile, as a plain VM runs."""
		plan = make_plan("resize-profileless-from", rates=[{"cluster": "", "currency": "INR", "rate": 3000}])
		sub = subscriptions.create_subscription(TEAM, CLUSTER, plan=plan).name
		server = self._ready(sub)
		frappe.db.set_value(
			"Virtual Machine", server, {"vcpus": 2, "memory_megabytes": 8192, "disk_gigabytes": 40}
		)
		return sub

	def test_begin_resize_onto_a_profileless_preset_keeping_the_current_disk(self):
		"""A plan family without profiles still moves onto a larger plan and keeps the current
		disk, billed at the plan's bundle price."""
		sub = self._profileless_preset()
		plan = make_plan(
			"resize-profileless-to",
			rates=[{"cluster": "", "currency": "INR", "rate": 5000}],
			includes=[
				{"resource_type": "Compute", "quantity": 4, "unit": "vCPU"},
				{"resource_type": "Memory", "quantity": 16, "unit": "GB"},
				{"resource_type": "Disk", "quantity": 80, "unit": "GB"},
			],
		)

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			result = subscriptions.begin_resize(sub, plan=plan, disk_gigabytes=40)

		self.assertEqual(frappe.db.get_value("Resource Action", result["action"], "status"), "Succeeded")
		doc = frappe.get_doc("Subscription", sub)
		self.assertEqual((doc.pricing_mode, doc.sub_category), ("Composed", None))
		self.assertEqual(self._segments(sub)[-1].locked_rate, 5000)

	def test_begin_resize_refuses_a_custom_shape_without_a_profile_before_the_vm(self):
		sub = self._profileless_preset()

		with self.assertRaisesRegex(frappe.ValidationError, "optimisation profile"):
			subscriptions.begin_resize(sub, includes=BIG)

		self.resize_server.assert_not_called()
		self.assertFalse(
			frappe.db.exists(
				"Resource Action", {"server": frappe.db.get_value("Subscription", sub, "server_id")}
			)
		)

	def test_begin_resize_refuses_an_off_ratio_shape_before_the_vm(self):
		sub = self._provision()
		server = self._ready(sub)
		off_ratio = [
			{"resource_type": "Compute", "quantity": 4, "unit": "vCPU"},
			{"resource_type": "Memory", "quantity": 8, "unit": "GB"},  # General needs 16
			{"resource_type": "Disk", "quantity": 40, "unit": "GB"},
		]

		with self.assertRaises(frappe.ValidationError):
			subscriptions.begin_resize(sub, includes=off_ratio, sub_category="General")

		self.resize_server.assert_not_called()
		self.assertFalse(frappe.db.exists("Resource Action", {"server": server}))

	def test_resize_config_rounds_a_fractional_disk_up(self):
		"""Atlas reports MiB, so a 12800 MiB disk mirrors as 12.5 GB. The resize API takes
		whole GB, so the console must receive a disk it can send back."""
		from central.billing.api.dashboard.catalog import get_composed_config

		plan = make_plan("resize-fractional-disk", rates=[{"cluster": "", "currency": "INR", "rate": 1500}])
		sub = subscriptions.create_subscription(TEAM, CLUSTER, plan=plan).name
		server = self._ready(sub)
		frappe.db.set_value("Virtual Machine", server, "disk_gigabytes", 12.5)

		self.assertEqual(get_composed_config(server, team=TEAM)["disk_gb"], 13)

	def test_begin_resize_onto_a_smaller_preset_keeps_the_larger_disk(self):
		"""CPU and memory only: a plan with less disk than the server still fits, because
		the server keeps its own disk."""
		sub = self._provision()  # SMALL, 40 GB disk
		self._ready(sub)
		plan = make_plan(
			"resize-preset-smaller-disk",
			rates=[{"cluster": "", "currency": "INR", "rate": 500}],
			includes=[
				{"resource_type": "Compute", "quantity": 1, "unit": "vCPU"},
				{"resource_type": "Memory", "quantity": 4, "unit": "GB"},
				{"resource_type": "Disk", "quantity": 20, "unit": "GB"},
			],
			sub_category="General",
		)

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			result = subscriptions.begin_resize(sub, plan=plan, disk_gigabytes=40)

		self.assertTrue(result["queued"])
		self.assertEqual(
			{row.resource_type: row.quantity for row in frappe.get_doc("Subscription", sub).includes},
			{"Compute": 1, "Memory": 4, "Disk": 40},
		)

	def test_begin_resize_is_a_noop_on_the_same_config(self):
		sub = self._provision()
		self._ready(sub)
		with patch("frappe.enqueue") as enqueue:
			result = subscriptions.begin_resize(sub, includes=SMALL, sub_category="General")
		self.assertEqual(result, {"queued": False, "resized": False})
		enqueue.assert_not_called()

	def test_begin_resize_rejects_disk_shrink_synchronously(self):
		sub = self._provision()  # SMALL — 40 GB disk
		server = self._ready(sub)
		frappe.db.set_value("Virtual Machine", server, "disk_gigabytes", 100)  # server grew to 100 GB
		with patch("frappe.enqueue") as enqueue:
			with self.assertRaisesRegex(frappe.ValidationError, "Disk can't shrink"):
				subscriptions.begin_resize(sub, includes=BIG, sub_category="General")  # BIG is 40 GB
		enqueue.assert_not_called()  # refused before anything is queued
		self.assertFalse(frappe.db.exists("Resource Action", {"resource_id": server}))

	def test_begin_resize_rejects_over_headroom_preset_synchronously(self):
		sub = self._provision()
		server = self._ready(sub)
		set_team_tier(TEAM, max_spend=4000)
		plan = make_plan("over-headroom-sync", rates=[{"cluster": "", "currency": "INR", "rate": 5000}])
		with patch("frappe.enqueue") as enqueue:
			with self.assertRaises(frappe.ValidationError):
				subscriptions.begin_resize(sub, plan=plan)
		enqueue.assert_not_called()  # rejected up front, nothing queued
		self.assertFalse(frappe.db.exists("Resource Action", {"resource_id": server}))

	def test_begin_resize_refuses_a_retired_plan(self):
		"""A team keeps a retired plan it runs, but cannot move onto one."""
		sub = self._provision()
		server = self._ready(sub)
		plan = make_plan("resize-retired", rates=[{"cluster": "", "currency": "INR", "rate": 100}])
		frappe.db.set_value("Plan", plan, "is_active", 0)
		with patch("frappe.enqueue") as enqueue:
			with self.assertRaisesRegex(frappe.ValidationError, "not available"):
				subscriptions.begin_resize(sub, plan=plan)
		enqueue.assert_not_called()
		self.assertFalse(frappe.db.exists("Resource Action", {"resource_id": server}))

	def test_begin_resize_grows_the_disk_of_a_retired_plan_it_runs(self):
		plan = make_plan(
			"resize-retired-own",
			rates=[{"cluster": "", "currency": "INR", "rate": 3000}],
			sub_category="General",
		)
		sub = subscriptions.create_subscription(TEAM, CLUSTER, plan=plan).name
		self._ready(sub)
		frappe.db.set_value("Plan", plan, "is_active", 0)
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			result = subscriptions.begin_resize(sub, plan=plan, disk_gigabytes=200)
		self.assertTrue(result["resized"])

	def test_resize_up_needs_a_way_to_pay_and_resize_down_does_not(self):
		def rows(shape):
			# Fresh rows: insert writes child-row keys into the dicts it is given.
			return [{key: row[key] for key in ("resource_type", "quantity", "unit")} for row in shape]

		big_rows, small_rows = rows(BIG), rows(SMALL)
		big = self._provision(rows(BIG))
		frappe.db.set_value("Virtual Machine", self._ready(big), "atlas_vm_id", "vm-resize-big")
		small = self._provision(rows(SMALL))
		self._ready(small)
		frappe.db.delete("Payment Method", {"team": TEAM})

		with patch("frappe.enqueue") as enqueue:
			with self.assertRaises(frappe.ValidationError) as caught:
				subscriptions.begin_resize(small, includes=big_rows, sub_category="General")
		self.assertEqual(caught.exception.envelope["code"], "PAYMENT_METHOD_REQUIRED")
		enqueue.assert_not_called()

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			result = subscriptions.begin_resize(big, includes=small_rows, sub_category="General")
		self.assertTrue(result["resized"])

	def test_a_pending_resize_holds_the_headroom_it_adds(self):
		first, second = self._enabled_server("vm-resize-first"), self._enabled_server("vm-resize-second")
		# Room for one server to grow by 3000, not for both.
		set_team_tier(TEAM, max_spend=2 * 3400 + 3000)

		with patch("frappe.enqueue"):
			action = subscriptions.begin_resize(first, includes=BIG, sub_category="General")["action"]
			with self.assertRaisesRegex(frappe.ValidationError, "spending limit"):
				subscriptions.begin_resize(second, includes=BIG, sub_category="General")
			self.assertEqual(frappe.db.get_value("Resource Action", action, "reserved_monthly_rate"), 3000)

			frappe.db.set_value("Resource Action", action, "status", "Failed")
			self.assertTrue(
				subscriptions.begin_resize(second, includes=BIG, sub_category="General")["queued"]
			)

	def test_an_accepted_resize_is_billed_when_the_limit_has_moved(self):
		sub = self._enabled_server("vm-resize-test")
		with patch("frappe.enqueue"):
			action = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")["action"]
		set_team_tier(TEAM, max_spend=100)

		_process_locked(action)

		self.assertEqual(frappe.db.get_value("Resource Action", action, "status"), "Succeeded")
		self.assertEqual([segment.locked_rate for segment in self._segments(sub)], [3400, 6400])

	def _enabled_server(self, atlas_vm_id: str) -> str:
		rows = [{key: row[key] for key in ("resource_type", "quantity", "unit")} for row in SMALL]
		sub = self._provision(rows)
		frappe.db.set_value("Virtual Machine", self._ready(sub), "atlas_vm_id", atlas_vm_id)
		frappe.db.set_value("Subscription", sub, "enabled", 1)
		return sub

	def test_begin_resize_refuses_an_extra_priced_row(self):
		sub = self._provision()
		self._ready(sub)
		includes = [*BIG, {"resource_type": "Snapshot", "quantity": -10000, "unit": "GB"}]
		with patch("frappe.enqueue") as enqueue:
			with self.assertRaisesRegex(frappe.ValidationError, "Remove"):
				subscriptions.begin_resize(sub, includes=includes, sub_category="General")
		enqueue.assert_not_called()
		self.assertEqual(len(self._segments(sub)), 1)

	def test_begin_resize_returns_the_action_already_running(self):
		sub = self._provision()
		self._ready(sub)
		with patch("frappe.enqueue") as enqueue:
			first = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
			second = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
		self.assertEqual(second["action"], first["action"])
		self.assertEqual(enqueue.call_count, 1)

	def test_begin_resize_relocks_inline_when_there_is_no_live_vm(self):
		sub = self._provision()  # server defaults to Pending (never started)
		with patch("frappe.enqueue") as enqueue:
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
		self.assertEqual(result, {"queued": False, "resized": True})
		enqueue.assert_not_called()  # nothing slow to defer
		self.assertEqual(len(self._segments(sub)), 2)  # re-priced inline

	def test_begin_resize_rejects_a_live_server_without_an_atlas_identity(self):
		sub = self._provision()
		server = frappe.db.get_value("Subscription", sub, "server_id")
		frappe.db.set_value("Virtual Machine", server, {"status": "Stopped", "atlas_vm_id": None})

		with self.assertRaisesRegex(frappe.ValidationError, "no verified regional identity"):
			subscriptions.begin_resize(sub, includes=BIG, sub_category="General")

		self.assertFalse(frappe.db.exists("Resource Action", {"resource_id": server}))

	def test_failed_remote_resize_is_recorded_on_the_action(self):
		sub = self._provision()
		self._ready(sub)
		self.resize_server.side_effect = AtlasConnectionError("host unavailable")
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
		action = frappe.get_doc("Resource Action", result["action"])
		self.assertEqual(action.status, "Uncertain")
		self.assertIn("host unavailable", action.diagnostic)
		self.assertEqual(len(self._segments(sub)), 1)  # billing stayed on the old segment

	def test_unconfirmed_remote_shape_does_not_relock_billing(self):
		sub = self._provision()
		self._ready(sub)
		with patch("frappe.enqueue"):
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")

		self.resize_server.side_effect = lambda _server, _shape, _plan: None
		_process_locked(result["action"])

		action = frappe.get_doc("Resource Action", result["action"])
		self.assertEqual(action.status, "Uncertain")
		self.assertIn(
			"did not report the requested server size",
			action.diagnostic,
		)
		self.assertEqual(len(self._segments(sub)), 1)

	def test_billing_failure_recovers_without_repeating_the_remote_resize(self):
		sub = self._provision()
		server = self._ready(sub)
		with patch("frappe.enqueue"):
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")

		def record_target(_server, shape, _plan):
			frappe.db.set_value("Virtual Machine", server, {**shape, "status": "Running"})
			_server.reload()

		self.resize_server.side_effect = record_target
		with patch(
			"central.billing.catalog.subscriptions.apply_resize_billing",
			side_effect=RuntimeError("billing unavailable"),
		):
			_process_locked(result["action"])

		action = frappe.get_doc("Resource Action", result["action"])
		self.assertEqual(action.status, "Sent")
		self.assertIn("billing unavailable", action.diagnostic)
		self.assertEqual(len(self._segments(sub)), 1)

		with patch("central.integrations.servers.observe_server"):
			_process_locked(action.name)
		self.assertEqual(frappe.db.get_value("Resource Action", action.name, "status"), "Succeeded")
		self.assertEqual(self.resize_server.call_count, 1)
		self.assertEqual(len(self._segments(sub)), 2)

	def test_recovery_observes_before_repeating_a_dispatched_resize(self):
		sub = self._provision()
		server = self._ready(sub)
		with patch("frappe.enqueue"):
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")
		action = frappe.get_doc("Resource Action", result["action"])
		action.db_set("status", "Dispatching")
		frappe.db.set_value(
			"Virtual Machine",
			server,
			{**action.get_resize_configuration().shape.model_dump(), "status": "Running"},
		)

		with patch("central.integrations.servers.observe_server") as observe:
			_process_locked(action.name)

		observe.assert_called_once()
		self.resize_server.assert_not_called()
		self.assertEqual(frappe.db.get_value("Resource Action", action.name, "status"), "Succeeded")

	def test_revoked_resize_permission_fails_before_dispatch(self):
		sub = self._provision()
		self._ready(sub)
		with patch("frappe.enqueue"):
			result = subscriptions.begin_resize(sub, includes=BIG, sub_category="General")

		with patch("central.infrastructure.doctype.resource_action.resource_action.can", return_value=False):
			_process_locked(result["action"])

		self.assertEqual(frappe.db.get_value("Resource Action", result["action"], "status"), "Failed")
		self.resize_server.assert_not_called()
