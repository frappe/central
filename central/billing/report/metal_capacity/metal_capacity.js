// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.query_reports["Metal Capacity"] = {
	filters: [
		{
			fieldname: "group_by",
			label: __("Group By"),
			fieldtype: "Select",
			options: ["Region", "Machine"],
			default: "Region",
			reqd: 1,
		},
		{
			fieldname: "region",
			label: __("Region"),
			fieldtype: "Link",
			options: "Region",
		},
		{
			fieldname: "metal_server",
			label: __("Metal Server"),
			fieldtype: "Link",
			options: "Metal Server",
			depends_on: "eval:doc.group_by == 'Machine'",
		},
		{
			fieldname: "chart_resource",
			label: __("Chart"),
			fieldtype: "Select",
			options: ["vCPU", "Memory (GiB)", "Disk (GiB)"],
			default: "vCPU",
			depends_on: "eval:doc.group_by == 'Machine'",
		},
	],
};
