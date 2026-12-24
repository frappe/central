// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.listview_settings["AI Trial Key"] = {
	onload(listview) {
		listview.page.add_inner_button(__("Rotate Live Keys"), () =>
			frappe.prompt(
				[
					{
						fieldtype: "HTML",
						options: `<p class="text-muted">${__(
							"Grove gives each chosen key a new secret. Each old secret stops working within a minute.",
						)}</p>`,
					},
					{
						fieldname: "running",
						fieldtype: "Check",
						label: __("Keys on running servers"),
						default: 1,
						description: __("The server takes its new secret at once."),
					},
					{
						fieldname: "sleeping",
						fieldtype: "Check",
						label: __("Keys on sleeping servers"),
						description: __("Each sleeping server wakes to take its new secret."),
					},
					{
						fieldname: "other",
						fieldtype: "Check",
						label: __("All other keys"),
						default: 1,
						description: __(
							"Available keys, and keys on a server that is stopped or not created yet. Such a server takes its new secret within an hour after it next runs.",
						),
					},
				],
				(states) =>
					frappe
						.call({
							method: "central.services.doctype.ai_trial_key.ai_trial_key.rotate_live_keys",
							args: states,
							freeze: true,
						})
						.then(({ message: count }) => {
							frappe.show_alert({
								message: __("{0} keys queued for rotation", [count]),
								indicator: "green",
							});
							listview.refresh();
						}),
				__("Rotate Live Keys"),
				__("Rotate"),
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
