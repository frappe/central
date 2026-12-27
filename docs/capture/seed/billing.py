import frappe

from central.billing.catalog.plan_setup import STARTER_PLANS
from central.billing.demo import _factory as factory
from central.billing.demo import demo_scenarios as scenarios
from seed.overlay import HERO_SLUG

REGION = "bom"
# The documented team shows a settled bill, not a payment still in flight.
HERO_STATE = "partial_card"

# The production VM Plans, under the keys that the billing demo scenarios use.
# (key, title, vCPU, memory GB, disk GB, included transfer GB, INR a month)
PLAN_SIZES = [
	("plan-1vcpu", "Standard", 1, 4, 50, 100, 5000),
	("plan-2vcpu", "Growth", 2, 8, 100, 200, 10000),
	("plan-4vcpu", "Pro", 4, 16, 200, 400, 20000),
	("plan-8vcpu", "Business", 8, 32, 400, 800, 40000),
	("plan-12vcpu", "Premium", 12, 48, 600, 1200, 60000),
	("plan-16vcpu", "Elite", 16, 64, 800, 1600, 80000),
]
# Production prices a USD plan at its INR price divided by 100.
EXCHANGE_RATES = {"INR": 1.0, "USD": 100.0}


def seed() -> None:
	"""Run the billing demo with every resource in the one documented region.

	The billing demo wipes all billing and server rows, so it only runs on a site marked `docs_demo_site`.
	"""
	_clear_overlay()
	factory.CLUSTERS = [(REGION, "India — Mumbai", "INR")]
	factory.CLUSTER_MULT = {REGION: 1.0}
	factory.PLAN_SIZES = PLAN_SIZES
	factory.FX = EXCHANGE_RATES
	scenarios.TEAMS = [
		(
			slug,
			tier,
			currency,
			HERO_STATE if slug == HERO_SLUG else state,
			[(REGION, plan) for _cluster, plan in resources],
			resize,
		)
		for slug, tier, currency, state, resources, resize in scenarios.TEAMS
	]
	# A USD team is a customer outside India, even when its servers run in Mumbai.
	scenarios._profile = lambda team, slug, currency, cluster: factory._profile(
		team, slug, currency, cluster if currency == "INR" else "me-dubai"
	)
	# The demo raises catalog prices to show a locked rate. The docs show production prices.
	scenarios._raise_catalog_prices = lambda: None
	scenarios.seed()
	_use_production_titles()
	_hide_starter_plans()
	frappe.db.commit()


def _use_production_titles() -> None:
	"""The plan builder prefixes its sub-category, such as `General — Pro`. Production shows `Pro`."""
	for key, title, *_size in PLAN_SIZES:
		frappe.db.set_value("Plan", factory.plan_name(key), "title", title, update_modified=False)


def _clear_overlay() -> None:
	"""Remove what the overlay adds, so the billing demo can drop and rebuild its teams."""
	from seed.overlay import TEAM_NAME

	for doctype in (
		"Site Domain",
		"Site",
		"VM Snapshot",
		"Server SSH Key",
		"Team SSH Key",
		"Team Invitation",
	):
		frappe.db.delete(doctype)
	frappe.db.set_value("Team", {"team_name": TEAM_NAME}, "team_name", HERO_SLUG)


def _hide_starter_plans() -> None:
	"""A fresh install adds a starter plan ladder, which production does not sell."""
	for slug, *_plan in STARTER_PLANS:
		frappe.db.set_value("Plan", slug, "is_active", 0, update_modified=False)
