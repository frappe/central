// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.listview_settings["Customer Month"] = {
	get_indicator(doc) {
		const colours = {
			New: "green",
			Reactivated: "green",
			Expansion: "blue",
			Contraction: "orange",
			Flat: "gray",
			Churned: "red",
		};
		return [__(doc.movement), colours[doc.movement], `movement,=,${doc.movement}`];
	},
};
