// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.listview_settings["AI Trial Key"] = {
	onload(listview) {
		listview.page.add_inner_button(__("Rotate Live Keys"), () =>
			frappe.confirm(
				__(
					"Give every available and assigned key a new secret at Grove? Each old secret stops working within a minute. Every sleeping trial server wakes to take its new secret.",
				),
				() =>
					frappe
						.call({
							method: "central.services.doctype.ai_trial_key.ai_trial_key.rotate_live_keys",
							freeze: true,
						})
						.then(({ message: count }) => {
							frappe.show_alert({
								message: __("{0} keys queued for rotation", [count]),
								indicator: "green",
							});
							listview.refresh();
						}),
			),
		);
		listview.page.add_inner_button(__("Revoke Available Keys"), () =>
			frappe.confirm(
				__("Revoke every available key at Grove? Assigned keys keep running."),
				() =>
					frappe
						.call({
							method: "central.services.doctype.ai_trial_key.ai_trial_key.revoke_available_keys",
							freeze: true,
						})
						.then(({ message: count }) => {
							frappe.show_alert({
								message: __("{0} keys queued for revoke", [count]),
								indicator: "green",
							});
							listview.refresh();
						}),
			),
		);
	},
};
