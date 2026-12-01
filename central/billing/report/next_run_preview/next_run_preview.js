// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.query_reports["Next Run Preview"] = {
	filters: [
		{
			fieldname: "next_run",
			label: __("Next Run"),
			fieldtype: "Select",
			options: [
				"",
				"Will Fail",
				"Held",
				"Will Charge",
				"Credit Covers It",
				"Below Minimum",
				"Nothing to Bill",
			],
		},
	],

	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		const colours = { "Will Fail": "red", Held: "orange", "Will Charge": "blue" };
		if (column.fieldname === "next_run" && data && colours[data.next_run]) {
			return `<span class="indicator-pill ${colours[data.next_run]}">${value}</span>`;
		}
		return value;
	},
};
