// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.query_reports["Credit Book"] = {
	filters: [
		{
			fieldname: "team",
			label: __("Team"),
			fieldtype: "Link",
			options: "Team",
		},
		{
			fieldname: "currency",
			label: __("Currency"),
			fieldtype: "Link",
			options: "Currency",
		},
		{
			fieldname: "expiring_only",
			label: __("Only free credit expiring in 60 days"),
			fieldtype: "Check",
		},
		{
			fieldname: "include_internal",
			label: __("Include internal teams"),
			fieldtype: "Check",
		},
	],
};
