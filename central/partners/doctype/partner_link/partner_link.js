// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Partner Link", {
	refresh(frm) {
		// After a link ends the partner no longer sees the customer, but still pays to the end
		// of the month, so an operator changes its limit here.
		const is_operator = frappe.user.has_role("System Manager");
		if (is_operator && frm.doc.status === "Ended" && is_partner_paying(frm.doc)) {
			frm.add_custom_button(__("Change Partner Spending Limit"), () => change_partner_limit(frm));
		}
	},
});

function is_partner_paying(doc) {
	const today = frappe.datetime.get_today();
	return (
		doc.partner_pays_from &&
		doc.partner_pays_from <= today &&
		(!doc.partner_pays_until || doc.partner_pays_until >= today)
	);
}

function change_partner_limit(frm) {
	frappe.prompt(
		[
			{
				fieldname: "spending_limit",
				fieldtype: "Currency",
				label: __("Monthly limit, before tax"),
				description: __("0 removes the limit."),
				default: frm.doc.spending_limit,
				non_negative: 1,
			},
		],
		({ spending_limit }) =>
			frappe
				.call({
					method: "central.api.partners.set_partner_spending_limit",
					args: { link: frm.doc.name, spending_limit, owner: "Partner" },
					freeze: true,
				})
				.then(() => {
					frappe.show_alert({ message: __("Spending limit changed"), indicator: "green" });
					frm.reload_doc();
				}),
		__("Change Partner Spending Limit"),
		__("Save")
	);
}
