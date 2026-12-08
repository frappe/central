# Copyright (c) 2026, frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_first_day, get_last_day

from central.billing.catalog.subscriptions import set_standing, spending_limit_run_rate
from central.billing.revenue.invoicing.lines import team_line_items
from central.billing.revenue.usage_ledger import utc_day_start, utc_today
from central.billing.tests.utils import (
	complete_billing_profile,
	ensure_team,
	ensure_trust_tier_level,
	make_plan,
	seed_running_resource,
	set_team_tier,
)
from central.integrations.grove import GroveClient, GroveUnavailable
from central.resource_actions import start_first_ai_plan
from central.services import ai, ai_plan

TEAM = "team-ai-plan"
PILOT_OFFERING = "central.infrastructure.doctype.vm_snapshot.vm_snapshot.is_pilot_offering"


def subscription_keys(*keys: tuple[str, str], server: str | None = None) -> dict:
	rows = [{"name": name, "status": status, "server": server} for name, status in keys]
	return {"keys": [], "subscription": {"keys": rows}}


class TestAIPlan(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		# The hourly job commits each team; tests roll back instead.
		self.enterContext(patch.object(frappe.db, "commit"))
		self.grove = self.enterContext(patch.object(GroveClient, "from_settings")).return_value
		self.grove.get_figures.return_value = subscription_keys()
		self.enterContext(patch("central.resource_actions.require_payment_method_or_credit"))
		ensure_team(TEAM)
		complete_billing_profile(TEAM)
		# Its own level: other tests replace the seeded ladder and commit.
		set_team_tier(TEAM, "ai-plan-entry")

	def held(self) -> str | None:
		held = ai_plan.get_held_plan(TEAM)
		return held.plan if held else None

	def booked(self) -> tuple:
		return frappe.db.get_value(
			"Team Service", ai.get_ai_service(TEAM), ["booked_plan", "booked_from"], as_dict=False
		)

	def book_for_today(self) -> None:
		frappe.db.set_value("Team Service", ai.get_ai_service(TEAM), "booked_from", utc_today())

	def month_lines(self, months_back: int = 0) -> list[tuple]:
		period_start = get_first_day(utc_today(), d_months=-months_back)
		lines = team_line_items(TEAM, period_start, get_last_day(period_start))
		return [(line["plan"], line["amount"]) for line in lines if line["unit"] == "month"]

	def test_a_first_plan_and_a_bigger_one_start_at_once(self):
		ai_plan.set_plan(TEAM, "ai-20")

		self.assertEqual(self.held(), "ai-20")
		self.grove.set_allowance.assert_called_with(TEAM, 20)
		# The plan takes no room from the spending limit, and bills one flat line for its month.
		self.assertEqual(spending_limit_run_rate(TEAM), 0)
		self.assertEqual(self.month_lines(), [("ai-20", 1700)])
		self.assertEqual(self.month_lines(months_back=1), [])

		ai_plan.set_plan(TEAM, "ai-40")

		self.assertEqual(self.held(), "ai-40")
		self.grove.set_allowance.assert_called_with(TEAM, 40)
		self.assertEqual(self.month_lines(), [("ai-40", 3400)])

	def test_a_smaller_plan_is_booked_and_the_month_bills_the_plan_held_at_its_end(self):
		ai_plan.set_plan(TEAM, "ai-40")
		created = {"subscription": ai_plan.get_held_plan(TEAM).name, "change_type": "Created"}
		frappe.db.set_value("Subscription Change", created, "effective_at", "2026-01-01 00:00:00")
		self.grove.set_allowance.reset_mock()

		ai_plan.set_plan(TEAM, "ai-20")

		next_month = get_first_day(utc_today(), d_months=1)
		self.assertEqual((self.held(), self.booked()), ("ai-40", ("ai-20", next_month)))
		self.grove.set_allowance.assert_not_called()
		# The job leaves a booking alone until its day.
		ai_plan.apply_booked_plans()
		self.assertEqual(self.held(), "ai-40")

		self.book_for_today()
		ai_plan.apply_booked_plans()

		self.assertEqual((self.held(), self.booked()), ("ai-20", (None, None)))
		self.grove.set_allowance.assert_called_once_with(TEAM, 20)
		self.assertEqual(self.month_lines(months_back=1), [("ai-40", 3400)])
		self.assertEqual(self.month_lines(), [("ai-20", 1700)])

	def test_the_held_plan_clears_a_booking_and_the_page_reads_both(self):
		ai_plan.set_plan(TEAM, "ai-40")
		ai_plan.set_plan(TEAM, "ai-20")
		self.grove.get_figures.return_value = {"subscription": {"allowance": 40, "week_spent": 3, "keys": []}}

		page = ai_plan.get_overview(TEAM)

		booked_from = str(get_first_day(utc_today(), d_months=1))
		self.assertEqual(
			(page["plan"], page["booked_plan"], page["booked_from"]), ("ai-40", "ai-20", booked_from)
		)
		self.assertEqual((page["usage"], page["has_server"]), ({"allowance": 40, "week_spent": 3}, False))
		# The page still shows the plan while Grove is down.
		self.grove.get_figures.side_effect = GroveUnavailable
		page = ai_plan.get_overview(TEAM)
		self.assertEqual((page["plan"], page["usage"], page["unavailable"]), ("ai-40", None, True))

		ai_plan.set_plan(TEAM, "ai-40")

		self.assertEqual((self.held(), self.booked()), ("ai-40", (None, None)))

	def test_a_cancel_ends_the_plan_on_its_day_and_revokes_its_keys(self):
		ai_plan.set_plan(TEAM, "ai-20")
		subscription = ai_plan.get_held_plan(TEAM).name
		created = {"subscription": subscription, "change_type": "Created"}
		frappe.db.set_value("Subscription Change", created, "effective_at", "2026-01-01 00:00:00")
		self.grove.get_figures.return_value = subscription_keys(("live", "active"), ("gone", "revoked"))

		ai_plan.set_plan(TEAM, None)

		self.assertEqual(self.booked(), (None, get_first_day(utc_today(), d_months=1)))
		self.grove.revoke_keys.assert_not_called()

		self.book_for_today()
		ai_plan.apply_booked_plans()

		self.assertIsNone(self.held())
		self.grove.set_allowance.assert_called_with(TEAM, 0)
		self.grove.revoke_keys.assert_called_once_with(TEAM, ["live"])
		# The plan ends at the start of its day, whenever the job ran, and bills nothing after.
		ended = {"subscription": subscription, "change_type": "Cancelled"}
		self.assertEqual(
			frappe.db.get_value("Subscription Change", ended, "effective_at"), utc_day_start(utc_today())
		)
		self.assertEqual(self.month_lines(), [])

	def test_a_paid_pilot_server_keeps_the_plan(self):
		make_plan("bundle-ai-plan")
		seed_running_resource(TEAM, "vm-ai-plan", "ai-plan-region", "bundle-ai-plan")
		frappe.db.set_value("Virtual Machine", "vm-ai-plan", "status", "Stopped")
		ai_plan.set_plan(TEAM, "ai-20")
		self.enterContext(patch(PILOT_OFFERING, return_value=True))

		with self.assertRaisesRegex(frappe.ValidationError, "needs an AI plan"):
			ai_plan.set_plan(TEAM, None)

		# A cancel booked before the server came is dropped on its day.
		frappe.db.set_value("Team Service", ai.get_ai_service(TEAM), "booked_from", utc_today())
		ai_plan.apply_booked_plans()
		self.assertEqual((self.held(), self.booked()), ("ai-20", (None, None)))

		frappe.db.set_value("Virtual Machine", "vm-ai-plan", "status", "Terminated")
		ai_plan.set_plan(TEAM, None)
		self.assertIsNotNone(self.booked()[1])

	def test_a_plan_the_trust_tier_does_not_list_is_refused(self):
		# Every level lists the smallest plan alone, but one, which has no list.
		frappe.db.set_value("Trust Tier Level", {"name": ("is", "set")}, "allowed_plans", '["ai-20"]')
		ensure_trust_tier_level("ai-plan-top")

		plans = {plan["name"]: plan for plan in ai_plan.get_plans(TEAM)}

		self.assertEqual(list(plans), ["ai-20", "ai-40", "ai-100"])
		self.assertEqual((plans["ai-20"]["unlocked"], plans["ai-40"]["unlocked"]), (True, False))
		self.assertEqual(plans["ai-40"]["unlocked_from"], "ai-plan-top")
		with self.assertRaisesRegex(frappe.ValidationError, "trust tier"):
			ai_plan.set_plan(TEAM, "ai-40")
		self.assertIsNone(self.held())

	def test_a_first_paid_pilot_server_starts_the_plan_it_names(self):
		pilot = Mock(image_tags={"purpose": "pilot"})

		self.assertIsNone(start_first_ai_plan(Mock(team=TEAM, ai_plan="ai-20"), Mock(image_tags={})))
		with self.assertRaisesRegex(frappe.ValidationError, "needs an AI plan"):
			start_first_ai_plan(Mock(team=TEAM, ai_plan=None), pilot)

		# With Grove down the server is created with no plan.
		self.grove.set_allowance.side_effect = GroveUnavailable
		self.assertIsNone(start_first_ai_plan(Mock(team=TEAM, ai_plan="ai-20"), pilot))
		self.assertIsNone(self.held())

		self.grove.set_allowance.side_effect = None
		self.assertEqual(start_first_ai_plan(Mock(team=TEAM, ai_plan="ai-20"), pilot), "ai-20")
		self.assertEqual(self.held(), "ai-20")

		# A team that holds a plan is not asked, and its new server keeps a plan it had cancelled.
		ai_plan.set_plan(TEAM, None)
		self.assertIsNone(start_first_ai_plan(Mock(team=TEAM, ai_plan="ai-100"), pilot))
		self.assertEqual((self.held(), self.booked()), ("ai-20", (None, None)))

	def test_a_failed_first_creation_ends_the_plan_unless_it_is_in_use(self):
		ai_plan.set_plan(TEAM, "ai-20")
		self.grove.get_figures.return_value = subscription_keys(("by-hand", "active"))

		ai_plan.undo_first_plan(TEAM, "server-1")
		self.assertEqual(self.held(), "ai-20")

		# The key the failed server booted with does not count as use. With Grove down the end is
		# booked for today, and the hourly job lands it: nothing bills.
		self.grove.get_figures.return_value = subscription_keys(("boot", "active"), server="server-1")
		self.grove.set_allowance.side_effect = GroveUnavailable
		ai_plan.undo_first_plan(TEAM, "server-1")
		self.assertEqual((self.held(), self.booked()), ("ai-20", (None, utc_today())))

		self.grove.set_allowance.side_effect = None
		ai_plan.apply_booked_plans()
		self.assertEqual((self.held(), self.month_lines()), (None, []))

	def test_a_paid_pilot_server_boots_with_a_key_that_grove_revokes_by_the_server(self):
		action = Mock(team=TEAM, is_free_trial=0, server_id="server-1")
		self.grove.provision_key.return_value = {"gateway_url": "https://gw", "api_key": "gr_secret"}
		self.assertIsNone(ai_plan.mint_server_key(action))
		ai_plan.revoke_server_keys(TEAM, "server-1")
		self.grove.provision_key.assert_not_called()
		self.grove.revoke_keys.assert_not_called()

		ai_plan.set_plan(TEAM, "ai-20")
		self.assertIsNone(ai_plan.mint_server_key(Mock(team=TEAM, is_free_trial=1)))
		config = ai_plan.mint_server_key(action)

		self.assertEqual(config, {"ai_keys": [{"gateway_url": "https://gw", "api_key": "gr_secret"}]})
		self.assertEqual(self.grove.provision_key.call_args.kwargs["server"], "server-1")

		ai_plan.revoke_server_keys(TEAM, "server-1")
		self.grove.revoke_keys.assert_called_once_with(TEAM, server="server-1")

		# A refused mint is logged and the server boots without AI.
		self.grove.provision_key.side_effect = Exception("Grove is down")
		with patch("frappe.log_error") as log_error:
			self.assertIsNone(ai_plan.mint_server_key(action))
		self.assertEqual(log_error.call_args.kwargs["reference_doctype"], "Resource Action")

	def test_keys_stay_paused_while_a_subscription_is_suspended_for_nonpayment(self):
		ai_plan.set_plan(TEAM, "ai-20")
		subscription = ai_plan.get_held_plan(TEAM).name
		set_standing(subscription, "Past Due", changed_by="dunning")
		set_standing(subscription, "Suspended", changed_by="dunning")

		ai.set_team_suspended(TEAM, False)
		self.grove.update_team.assert_called_with(TEAM, suspended=True)

		set_standing(subscription, "Current", changed_by="payment")
		ai.follow_account_standing(TEAM)
		self.grove.update_team.assert_called_with(TEAM, suspended=False)
