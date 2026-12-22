// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.listview_settings["Payment Method"] = {
	get_indicator(doc) {
		const colours = {
			"Pending Validation": "orange",
			Active: "green",
			Paused: "yellow",
			Failed: "red",
			Cancelled: "gray",
			Expired: "gray",
			Removed: "gray",
		};
		return [__(doc.status), colours[doc.status], `status,=,${doc.status}`];
	},
};
