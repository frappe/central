// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Team Mail Tenant", {
	refresh(frm) {
		if (frm.is_new()) return;

		const status = frm.doc.status;
		const is_operator = frappe.user.has_role("System Manager");
		if (status === "Pending") {
			add_action(frm, __("Retry Setup"), "provision");
		}
		if (status === "Active") {
			add_action(
				frm,
				__("Suspend"),
				"suspend",
				__("Suspend this Mail Tenant? Its domains stop taking mail, and the team can no longer manage it."),
			);
		}
		if (status === "Suspended") {
			add_action(frm, __("Resume"), "resume");
		}
		if (is_operator && frm.doc.tenant_id && status !== "Archived") {
			add_action(
				frm,
				__("Rotate Secret"),
				"rotate_secret",
				__("Issue a new tenant secret? The current one stops working at once."),
			);
		}
		if (is_operator && status !== "Archived") {
			add_action(
				frm,
				__("Archive"),
				"archive",
				__(
					"Archive this Mail Tenant? Mailroom deletes its domains and mailboxes. This cannot be undone.",
				),
			);
		}
	},
});

function add_action(frm, label, method, confirmation) {
	const run = () => frm.call({ doc: frm.doc, method, freeze: true }).then(() => frm.reload_doc());
	frm.add_custom_button(
		label,
		() => (confirmation ? frappe.confirm(confirmation, run) : run()),
		__("Actions"),
	);
}
