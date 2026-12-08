# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from frappe import _
from frappe.utils import flt

from central.billing.report._capacity import Fleet
from central.billing.report._columns import column
from central.billing.report.metal_capacity import by_region


def execute(filters: dict | None = None):
	"""How full the bare metal is, per region or per machine."""
	filters = filters or {}
	if filters.get("group_by") != "Machine":
		return by_region.execute(filters)
	return _by_machine(filters)


def _by_machine(filters: dict):
	"""How full each machine really is: physical, sellable, allocated, used and remaining, per resource."""
	fleet = Fleet(filters)
	rows = []
	for machine in fleet.machines:
		if filters.get("metal_server") and machine.name != filters["metal_server"]:
			continue
		for resource, numbers in fleet.capacity(machine).items():
			rows.append(_row(machine, resource, numbers))
	chart = _chart(rows, filters.get("chart_resource") or "vCPU")
	return get_columns(), rows, _message(fleet), chart, _summary(rows)


def _row(machine, resource: str, numbers: dict) -> dict:
	sellable = numbers["sellable"]
	used = numbers["used"]
	return {
		"metal_server": machine.name,
		"region": machine.region,
		"resource": resource,
		**numbers,
		"allocated_percent": _percent(numbers["allocated"], sellable),
		"used_percent": None if used is None else _percent(used, sellable),
	}


def _percent(part, whole) -> float:
	return flt(100 * flt(part) / flt(whole), 1) if flt(whole) else 0.0


def _message(fleet: Fleet) -> str:
	text = _(
		"Allocated includes Atlas's own platform servers (proxy, services) when telemetry answers. Used is measured on the host: memory used includes the host's own cache, so it can exceed what is allocated. Disk use is not measured yet."
	)
	if fleet.gaps:
		text += " " + _("No telemetry for: {0}. Set the Telemetry Data Source on the region.").format(
			", ".join(fleet.gaps)
		)
	if any(not machine.atlas_host_id for machine in fleet.machines):
		text += " " + _("Some machines have no Atlas host ID, so their allocation counts no Central server.")
	return text


def _chart(rows: list[dict], resource: str) -> dict | None:
	"""Allocated and remaining of one resource per machine, stacked to the sellable size, with use as a line.

	One resource at a time, because vCPUs and GiB do not share an axis."""
	these = [row for row in rows if row["resource"] == resource]
	if not these:
		return None
	datasets = [
		_series(_("Allocated"), "bar", these, "allocated"),
		_series(_("Remaining"), "bar", these, "remaining"),
	]
	if _has_use(these):
		datasets.append(_series(_("Used"), "line", these, "used"))
	return {
		"title": _(resource),
		"data": {"labels": [row["metal_server"] for row in these], "datasets": datasets},
		"type": "axis-mixed",
		"barOptions": {"stacked": 1},
	}


def _series(name: str, chart_type: str, rows: list[dict], field: str) -> dict:
	return {"name": name, "chartType": chart_type, "values": [flt(row[field], 1) for row in rows]}


def _has_use(rows: list[dict]) -> bool:
	return any(row["used"] is not None for row in rows)


def _summary(rows: list[dict]) -> list[dict]:
	summary = []
	for resource in ("vCPU", "Memory (GiB)", "Disk (GiB)"):
		these = [row for row in rows if row["resource"] == resource]
		sellable = sum(row["sellable"] for row in these)
		allocated = sum(row["allocated"] for row in these)
		summary.append(
			{
				"label": _("{0} Allocated").format(_(resource)),
				"value": f"{_percent(allocated, sellable)}% of {flt(sellable, 0):,.0f}",
				"datatype": "Data",
			}
		)
	return summary


def get_columns() -> list[dict]:
	return [
		column(_("Metal Server"), "metal_server", "Link", 150, options="Metal Server"),
		column(_("Region"), "region", "Link", 100, options="Region"),
		column(_("Resource"), "resource", "Data", 110),
		column(_("Physical"), "physical", "Float", 90, precision=0),
		column(_("Reserved by Host"), "reserved", "Float", 120, precision=0),
		column(_("Sellable"), "sellable", "Float", 90, precision=0),
		column(_("Allocated"), "allocated", "Float", 90, precision=1),
		column(_("Of Which Platform"), "platform", "Float", 120, precision=1),
		column(_("Allocated %"), "allocated_percent", "Percent", 100),
		column(_("Used"), "used", "Float", 80, precision=1),
		column(_("Used %"), "used_percent", "Percent", 80),
		column(_("Remaining"), "remaining", "Float", 100, precision=1),
	]
