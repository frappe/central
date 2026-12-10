import json

import frappe
from frappe.query_builder import DocType

from central.utils.units import millicores_to_vcpus

OLD_FIELDS = ("trial_baseline_cpu_millicores", "trial_cpu_window_minutes")


def execute() -> None:
	"""Copy the trial CPU baseline from Central Settings onto every plan a free trial server runs
	on, then delete the old settings. A plan whose CPU is not above the baseline keeps no baseline."""
	baseline_millicores, window_minutes = get_old_settings()
	if baseline_millicores:
		for name in get_trial_plan_names():
			set_trial_baseline(
				frappe.get_doc("Plan", name), millicores_to_vcpus(baseline_millicores), window_minutes
			)

	frappe.db.delete("Singles", {"doctype": "Central Settings", "field": ["in", OLD_FIELDS]})


def set_trial_baseline(plan, baseline_vcpus: float, window_minutes: int) -> None:
	"""A plan that already bursts keeps its own window, which its paid servers use."""
	if baseline_vcpus >= plan.server_vcpus:
		return

	values = {"trial_baseline_vcpus": baseline_vcpus}
	if not plan.burst_vcpus and window_minutes:
		values["burst_window_minutes"] = window_minutes
	plan.db_set(values)


def get_old_settings() -> tuple[int, int]:
	"""The old fields are gone from the schema, so read their raw values."""
	singles = DocType("Singles")
	rows = dict(
		frappe.qb.from_(singles)
		.select(singles.field, singles.value)
		.where((singles.doctype == "Central Settings") & singles.field.isin(OLD_FIELDS))
		.run()
	)
	return int(rows.get(OLD_FIELDS[0]) or 0), int(rows.get(OLD_FIELDS[1]) or 0)


def get_trial_plan_names() -> set[str]:
	"""Plans flagged for trials, and the plans free trial servers were created on."""
	names = set(frappe.get_all("Plan", filters={"available_on_trial": 1}, pluck="name"))
	payloads = frappe.get_all(
		"Resource Action",
		filters={"is_free_trial": 1, "action": "create"},
		pluck="request_payload",
	)
	names.update(json.loads(payload).get("plan") for payload in payloads if payload)
	names.discard(None)
	return {name for name in names if frappe.db.exists("Plan", name)}
