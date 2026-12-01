// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

const FREEZE_DAY = 10;

frappe.ui.form.on("Billing Month Snapshot", {
	refresh(frm) {
		if (has_ended(frm.doc.month) && frm.doc.has_month_figures) {
			frm.add_custom_button(__("Money Update"), () => show_money_update(frm));
		}
	},
});

function has_ended(month) {
	return frappe.datetime.str_to_obj(month) < frappe.datetime.str_to_obj(frappe.datetime.month_start());
}

function show_money_update(frm) {
	frappe.call({
		method: "central.billing.api.admin.revenue.get_money_update",
		args: { month: frm.doc.month },
		callback({ message }) {
			const dialog = new frappe.ui.Dialog({
				title: __("Money Update"),
				size: "large",
				fields: [
					{ fieldtype: "HTML", fieldname: "status" },
					{ fieldtype: "Code", fieldname: "text", options: "Markdown", read_only: 1 },
				],
				primary_action_label: __("Copy"),
				primary_action() {
					frappe.utils.copy_to_clipboard(message);
				},
			});
			dialog.fields_dict.status.$wrapper.html(status_banner(frm.doc));
			dialog.set_value("text", message);
			dialog.show();
		},
	});
}

function status_banner(doc) {
	if (doc.month_closed_on) {
		const text = __("Closed on {0}. These figures do not change.", [
			frappe.datetime.str_to_user(doc.month_closed_on),
		]);
		return `<div class="alert alert-success">${text}</div>`;
	}
	const closes_on = frappe.datetime.add_days(
		frappe.datetime.add_months(doc.month, 1),
		FREEZE_DAY - 1
	);
	const text = __("The month closes on {0}. Figures can still change until then.", [
		frappe.datetime.str_to_user(closes_on),
	]);
	return `<div class="alert alert-warning">${text}</div>`;
}
