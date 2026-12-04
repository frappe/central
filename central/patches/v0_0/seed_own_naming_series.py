import re

import frappe
from frappe.model.naming import NamingSeries

DOCTYPES = ("Support Access", "Support Session", "Team Role")


def execute():
	"""Start each DocType's own number series after the highest number its records already use.

	These DocTypes shared one counter with other DocTypes before. Names without the prefix, such as
	the system role Viewer, do not count. A counter that is already higher stays as it is."""
	for doctype in DOCTYPES:
		series = NamingSeries(frappe.get_meta(doctype).autoname)
		highest_used = get_highest_used_number(doctype, series.get_prefix())

		if highest_used > series.get_current_value():
			series.update_counter(highest_used)


def get_highest_used_number(doctype: str, prefix: str) -> int:
	pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
	names = frappe.get_all(doctype, filters={"name": ("like", f"{prefix}%")}, pluck="name")
	numbers = [int(match.group(1)) for name in names if (match := pattern.match(name))]
	return max(numbers, default=0)
