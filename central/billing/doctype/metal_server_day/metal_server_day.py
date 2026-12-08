# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import flt, getdate, now_datetime

from central.billing.platform.jobs import each_isolated
from central.billing.report._capacity import RESOURCES, Fleet

DOCTYPE = "Metal Server Day"
FIGURES = ("physical", "sellable", "allocated", "platform")
# Disk use is not measured on the host yet.
MEASURED = ("vcpus", "memory_gib")


class MetalServerDay(Document):
	def autoname(self):
		self.name = f"{self.metal_server}-{self.day}"


def on_doctype_update():
	frappe.db.add_unique(DOCTYPE, ["metal_server", "day"], constraint_name="unique_metal_server_day")
	frappe.db.add_index(DOCTYPE, ["day"])


def record_metal_server_days() -> None:
	"""Daily job: record how full each active machine is today, with the figures of Metal Capacity."""
	fleet = Fleet()
	machines = {machine.name: machine for machine in fleet.machines}
	each_isolated(DOCTYPE, "Metal Server", list(machines), lambda name: _record(fleet, machines[name]))


def _record(fleet: Fleet, machine) -> None:
	day = getdate()
	values = {
		"region": machine.region,
		"has_usage": int(bool(fleet.host_usage.get(machine.atlas_host_id))),
		"recorded_at": now_datetime(),
		**_figures(fleet.capacity(machine)),
	}
	name = frappe.db.exists(DOCTYPE, {"metal_server": machine.name, "day": day})
	row = (
		frappe.get_doc(DOCTYPE, name) if name else frappe.new_doc(DOCTYPE, metal_server=machine.name, day=day)
	)
	row.update(values)
	# Only this job writes a day: no role can create or edit one.
	row.save(ignore_permissions=True)


def _figures(capacity: dict[str, dict]) -> dict[str, float]:
	"""Capacity per resource label, as `<figure>_<resource field>` values."""
	values = {}
	for label, field, _reserved, _allocated in RESOURCES:
		numbers = capacity[label]
		values.update({f"{figure}_{field}": flt(numbers[figure]) for figure in FIGURES})
		if field in MEASURED:
			values[f"used_{field}"] = flt(numbers["used"])
	return values
