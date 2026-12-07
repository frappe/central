// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Payment Method", {
	refresh(frm) {
		// The server refuses anyone but an operator; the button only shows while the refund is owed.
		if (frm.doc.authorisation_payment_id && !frm.doc.authorisation_refunded_at) {
			frm.add_custom_button(__("Refund Authorisation"), () => refund_authorisation(frm));
		}
	},
});

function refund_authorisation(frm) {
	frappe.confirm(
		__("Refund the authorisation payment {0} now? A payment already refunded is not refunded again.", [
			frm.doc.authorisation_payment_id,
		]),
		() =>
			frappe
				.call({
					method: "central.billing.api.admin.teams.refund_mandate_authorisation",
					args: { payment_method: frm.doc.name },
					freeze: true,
				})
				.then(({ message }) => {
					const refunded = message?.authorisation_refunded_at;
					frappe.show_alert({
						message: refunded
							? __("Authorisation payment refunded")
							: __("Not refunded: {0}", [message?.authorisation_refund_error || __("not captured yet")]),
						indicator: refunded ? "green" : "orange",
					});
					frm.reload_doc();
				})
	);
}
