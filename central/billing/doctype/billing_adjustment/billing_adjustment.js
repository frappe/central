// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Billing Adjustment", {
	setup(frm) {
		frm.set_query("against_invoice", () => ({ filters: { team: frm.doc.team } }));
	},

	refresh(frm) {
		if (frm.is_new()) {
			frm.set_intro(
				__(
					"Saving adds this charge to the team's next invoice. To give money back, use Refund Part on the invoice instead."
				),
				"blue"
			);
			return;
		}
		if (frm.doc.status === "Open" && frappe.user.has_role("System Manager")) {
			frm.add_custom_button(__("Cancel Adjustment"), () => cancel_adjustment(frm));
		}
	},
});

function cancel_adjustment(frm) {
	frappe.confirm(__("Cancel this adjustment? No invoice will bill it."), () =>
		frm.call({ doc: frm.doc, method: "cancel_adjustment", freeze: true }).then(() => {
			frappe.show_alert({ message: __("Adjustment cancelled"), indicator: "green" });
			frm.reload_doc();
		})
	);
}
