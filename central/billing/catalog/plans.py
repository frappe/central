# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Live plan pricing reads.

Pricing is read live at purchase (human pace), locked at provision, and frozen
for billing (machine pace). This module serves the first role only.
"""

import frappe
from frappe import _
from frappe.utils.caching import redis_cache

from central.billing.catalog.composition import COMPUTE, DISK, MEMORY, composition_quantities
from central.billing.catalog.public_ips import get_public_ipv4_rates

# Memory-ratio pre-fills for the Plan Configurator (issue #33). Authoring-only:
# the ratio derives a default memory; the resulting GB is what's stored, never
# the ratio itself. 1 vCPU = 1000 millicores is the configurator's notion only.
RATIO_FACTORS = {"1:2": 2, "1:4": 4, "1:6": 6, "1:8": 8}


def configure_includes(
	vcpu: float, ratio: str = "1:2", disk_gb: float = 0, memory_gb: float | None = None
) -> list[dict]:
	"""Build plain Plan Includes rows from configurator inputs.

	Memory is pre-filled from the ratio (`vcpu × factor`) unless `memory_gb`
	overrides it — the ratio is a default, not a constraint, so off-ratio bundles
	(e.g. 1 vCPU + 3 GB) are allowed. Returns composition rows carrying only
	quantity/unit (no price, no millicores, no ratio).
	"""
	vcpu = frappe.utils.flt(vcpu)
	if ratio not in RATIO_FACTORS:
		frappe.throw(
			_("Unknown memory ratio {0!r}; expected one of {1}.").format(ratio, sorted(RATIO_FACTORS))
		)
	memory = (
		frappe.utils.flt(memory_gb)
		if memory_gb is not None
		else frappe.utils.flt(vcpu * RATIO_FACTORS[ratio])
	)
	return [
		{"resource_type": "Compute", "quantity": vcpu, "unit": "vCPU"},
		{"resource_type": "Memory", "quantity": memory, "unit": "GB"},
		{"resource_type": "Disk", "quantity": frappe.utils.flt(disk_gb), "unit": "GB"},
	]


def create_configured_plan(
	title: str,
	vcpu: float,
	ratio: str = "1:2",
	disk_gb: float = 0,
	memory_gb: float | None = None,
	billing_cycle: str = "Monthly",
	category: str = "VM Plans",
	sub_category: str | None = None,
) -> str:
	"""Create a bundle Plan from configurator inputs; return its (hash) name.

	The Plan is named by an opaque hash (sync-stable); `title` is the human label.
	Writes the derived composition into Plan Includes. Rates are authored separately
	as Catalog Rate documents (#27) — out of scope here.
	"""
	includes = configure_includes(vcpu, ratio=ratio, disk_gb=disk_gb, memory_gb=memory_gb)
	doc = frappe.get_doc(
		{
			"doctype": "Plan",
			"title": title,
			"category": category,
			"sub_category": sub_category,
			"billing_cycle": billing_cycle,
			"is_active": 1,
			"includes": includes,
		}
	).insert(ignore_permissions=True)
	return doc.name


def get_plan_pricing(plan: str, currency: str | None = None, cluster: str | None = None) -> dict:
	"""Return the live catalog snapshot for a bundle.

	With a currency (and optional cluster) the applicable rate is resolved
	(most-specific region match, else global). Never cached as authoritative.
	"""
	doc = frappe.get_doc("Plan", plan)
	return doc.as_pricing(currency=currency, cluster=cluster)


@redis_cache(ttl=24 * 60 * 60)
def get_public_price_list() -> dict:
	"""The list prices of every active paid server plan and of one public IPv4.

	Serves the public pricing pages, so it returns only global rates (a regional rate is
	not a list price) and leaves out trial plans and plans not shown on the pricing page.
	"""
	plans = frappe.get_all(
		"Plan",
		filters={
			"is_active": 1,
			"available_on_trial": 0,
			"show_on_pricing_page": 1,
			"category": ["in", ["Plain VMs", "VM Plans"]],
		},
		fields=["name", "title", "category"],
	)
	names = [plan.name for plan in plans]
	includes = frappe.get_all(
		"Plan Includes",
		filters={"parenttype": "Plan", "parent": ["in", names]},
		fields=["parent", "resource_type", "quantity"],
	)
	rates = frappe.get_all(
		"Catalog Rate",
		filters={"priced_doctype": "Plan", "priced_for": ["in", names]},
		fields=["priced_for", "cluster", "currency", "rate"],
	)

	return {
		"plans": [
			_public_plan(
				plan,
				[row for row in includes if row.parent == plan.name],
				[row for row in rates if row.priced_for == plan.name],
			)
			for plan in plans
		],
		"public_ipv4_rates": get_global_rates(get_public_ipv4_rates()),
	}


def _public_plan(plan, includes: list, rates: list) -> dict:
	quantities = composition_quantities(includes)
	return {
		"name": plan.name,
		"title": plan.title,
		"category": plan.category,
		"vcpus": quantities.get(COMPUTE, 0.0),
		"memory_gigabytes": quantities.get(MEMORY, 0.0),
		"disk_gigabytes": quantities.get(DISK, 0.0),
		"rates": get_global_rates(rates),
	}


def get_global_rates(rate_rows) -> dict[str, float]:
	"""`{currency: rate}` from the rate rows that apply in every region."""
	return {row.currency: row.rate for row in rate_rows if not row.cluster}


def is_idle_sleep_plan(plan: str | None) -> bool:
	"""Whether a server on `plan` sleeps when idle. The plan alone decides it."""
	return bool(plan and frappe.get_cached_value("Plan", plan, "sleeps_when_idle"))
