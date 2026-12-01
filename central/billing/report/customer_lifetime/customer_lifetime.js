// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.query_reports["Customer Lifetime"] = {
	filters: [
		{
			fieldname: "team",
			label: __("Team"),
			fieldtype: "Link",
			options: "Team",
		},
		{
			fieldname: "segment",
			label: __("Segment Now"),
			fieldtype: "Select",
			options: ["", "Small", "Medium", "Large"],
		},
	],
};
