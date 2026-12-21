// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Credit Transfer", {
	refresh(frm) {
		if (!frappe.user.has_role("System Manager")) return;

		if (["Awaiting Approval", "On Hold"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Approve"), () =>
				frappe.confirm(
					__("Move {0} from {1} to {2} now?", [
						format_currency(frm.doc.amount, frm.doc.currency),
						frm.doc.team,
						frm.doc.to_team,
					]),
					() => frm.call("approve").then(() => frm.reload_doc()),
				),
			);
		}
		if (["Pending", "Awaiting Approval", "On Hold"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Reject"), () =>
				frappe.confirm(__("Reject this transfer? No credit will move."), () =>
					frm.call("reject").then(() => frm.reload_doc()),
				),
			);
		}
		if (frm.doc.status === "Completed" && !frm.doc.journal_entry) {
			frm.add_custom_button(__("Retry Journal Entry"), () =>
				frm.call("retry_journal").then(() => frm.reload_doc()),
			);
		}
	},
});
