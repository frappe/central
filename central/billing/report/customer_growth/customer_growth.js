// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.query_reports["Customer Growth"] = {
	filters: [
		{
			fieldname: "month",
			label: __("Month"),
			fieldtype: "Date",
			description: __("Any day in the month to read. Empty reads the last closed month."),
		},
		{
			fieldname: "movement",
			label: __("Movement"),
			fieldtype: "Select",
			options: ["", "New", "Reactivated", "Expansion", "Contraction", "Flat", "Churned"],
		},
		{
			fieldname: "segment",
			label: __("Customer Size"),
			fieldtype: "Select",
			options: ["", "Small", "Medium", "Large"],
		},
	],
};
