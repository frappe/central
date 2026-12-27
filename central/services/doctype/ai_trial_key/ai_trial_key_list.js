// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.listview_settings["AI Trial Key"] = {
	onload(listview) {
		listview.page.add_inner_button(__("Rotate Keys"), () =>
			frappe.prompt(
				[
					{
						fieldtype: "HTML",
						options: `<p class="text-muted">${__(
							"Grove gives each chosen key a new secret. Each old secret stops working within a minute. A running server takes its new secret at once. A sleeping or stopped server is not woken: it takes the secret within minutes after it next runs.",
						)}</p>`,
					},
					{
						fieldname: "converted",
						fieldtype: "Check",
						label: __("Converted keys"),
						description: __("Keys a team holds since its trial converted."),
					},
					{
						fieldname: "remaining",
						fieldtype: "Check",
						label: __("Remaining keys"),
						default: 1,
						description: __("Available keys in the pools and keys assigned to a trial."),
					},
				],
				(chosen) =>
					frappe
						.call({
							method: "central.services.doctype.ai_trial_key.ai_trial_key.rotate_keys",
							args: chosen,
							freeze: true,
						})
						.then(({ message: count }) => {
							frappe.show_alert({
								message: __("{0} keys queued for rotation", [count]),
								indicator: "green",
							});
							listview.refresh();
						}),
				__("Rotate Keys"),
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
