// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Pilot Credential", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.status !== "Active" || !frappe.user.has_role("System Manager")) return;

		const add_action = (label, question, method) =>
			frm.add_custom_button(label, () =>
				frappe.confirm(question, async () => {
					await frm.call({ doc: frm.doc, method, freeze: true });
					await frm.reload_doc();
				}),
			);

		add_action(
			__("Revoke"),
			__("Revoke this credential? Its Pilot can no longer reach Central."),
			"revoke_from_desk",
		);

		if (frm.doc.server && frm.doc.token_hash) {
			add_action(
				__("Replace Credential"),
				__(
					"Send a new token to this server? The old token works until the server first uses the new one.",
				),
				"replace_from_desk",
			);
		}

		if (frm.doc.replacement_status === "Waiting for Server") {
			add_action(
				__("End Old Token"),
				__(
					"End the old token now? The new token is in the server metadata, but the server has not used it yet. If the server cannot read it, its Pilot loses access to Central.",
				),
				"end_old_token_from_desk",
			);
		}
	},
});
