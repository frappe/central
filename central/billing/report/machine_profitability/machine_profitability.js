// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.query_reports["Machine Profitability"] = {
	filters: [
		{
			fieldname: "window",
			label: __("Window"),
			fieldtype: "Select",
			options: ["This Month", "Since in Service"],
			default: "This Month",
			reqd: 1,
		},
		{
			fieldname: "region",
			label: __("Region"),
			fieldtype: "Link",
			options: "Region",
		},
		{
			fieldname: "usd_to_inr",
			label: __("USD to INR Rate"),
			fieldtype: "Float",
			depends_on: "eval:doc.window == 'This Month'",
		},
	],
};
