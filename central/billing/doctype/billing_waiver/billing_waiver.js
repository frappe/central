// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Billing Waiver", {
	setup(frm) {
		frm.set_query("subscription", "subscriptions", () => ({ filters: { team: frm.doc.team } }));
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
			"Cancel this waiver? Invoices made after this bill these days again. A waiver that a live invoice applied cannot be cancelled."
		),
		() =>
			frm.call({ method: "cancel_waiver", freeze: true }).then(() => {
				frappe.show_alert({ message: __("Waiver cancelled"), indicator: "green" });
				frm.reload_doc();
			})
	);
}
