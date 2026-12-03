// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Mail Settings", {
	refresh(frm) {
		if (!frm.doc.mailroom_url || !frm.doc.api_key) return;

		frm.add_custom_button(__("Test Connection"), () => test_connection(frm));
	},
});

function test_connection(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the settings before you test the connection."));
		return;
	}
	frm.call({ doc: frm.doc, method: "test_connection", freeze: true }).then(({ message }) => {
		const regions = message.mail_regions.map((region) => region.code).join(", ");
		frappe.msgprint({
			title: __("Connected to Mailroom"),
			indicator: "green",
			message: __("Connected as {0}. Mail regions: {1}.", [message.client, regions || __("none")]),
		});
	});
}
