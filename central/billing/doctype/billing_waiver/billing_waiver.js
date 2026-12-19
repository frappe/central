// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Billing Waiver", {
	setup(frm) {
		frm.set_query("subscription", "subscriptions", () => ({
			query: "central.billing.doctype.billing_waiver.billing_waiver.search_team_subscriptions",
			filters: { team: frm.doc.team },
		}));
	},

	refresh(frm) {
		if (frm.is_new()) {
			frm.set_intro(
				__(
					"Saving reissues the team's unpaid invoices that bill these days, so they leave the days out. A paid invoice that bills these days refuses the waiver."
				),
				"blue"
			);
			return;
		}
		if (frm.doc.status === "Active" && frappe.user.has_role("System Manager")) {
			frm.add_custom_button(__("Cancel Waiver"), () => cancel_waiver(frm));
		}
	},
});

function cancel_waiver(frm) {
	frappe.confirm(
		__(
			"Cancel this waiver? Each unpaid invoice that applied it is issued again and bills these days. A paid invoice that applied it refuses the cancel."
		),
		() =>
			frm.call({ doc: frm.doc, method: "cancel_waiver", freeze: true }).then(() => {
				frappe.show_alert({ message: __("Waiver cancelled"), indicator: "green" });
				frm.reload_doc();
			})
	);
}
