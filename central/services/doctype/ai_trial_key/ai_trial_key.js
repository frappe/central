// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("AI Trial Key", {
	refresh(frm) {
		if (frm.is_new()) return;

		const is_held_by_central = ["Available", "Assigned"].includes(frm.doc.status);
		if (is_held_by_central) add_revoke_button(frm);
		if ((is_held_by_central || frm.doc.status === "Converted") && !frm.doc.rotation) {
			add_rotate_button(frm);
		}
		if (frm.doc.status === "Assigned") add_raise_cap_button(frm);
	},
});

function add_revoke_button(frm) {
	const message =
		frm.doc.status === "Assigned"
			? __("Revoke this key at Grove? Its trial server can no longer call AI.")
			: __("Revoke this key at Grove?");
	frm.add_custom_button(__("Revoke Key"), () =>
		frappe.confirm(message, () =>
			frm.call({ doc: frm.doc, method: "revoke", freeze: true }).then(() => frm.reload_doc()),
		),
	);
}

function add_rotate_button(frm) {
	frm.add_custom_button(__("Rotate Key"), () =>
		frappe.confirm(
			__(
				"Give this key a new secret at Grove? The old secret stops working within a minute. A running server takes the new one at once. A sleeping or stopped server is not woken: it takes the new secret within minutes after it next runs, and its AI calls fail until then.",
			),
			() => frm.call({ doc: frm.doc, method: "rotate", freeze: true }).then(() => frm.reload_doc()),
		),
	);
}

function add_raise_cap_button(frm) {
	frm.add_custom_button(__("Raise Cap"), () =>
		frappe.prompt(
			{
				fieldname: "cap",
				fieldtype: "Currency",
				label: __("New cap (USD)"),
				default: frm.doc.cap,
				reqd: 1,
			},
			(values) =>
				frm
					.call({ doc: frm.doc, method: "raise_cap", args: { cap: values.cap }, freeze: true })
					.then(() => frm.reload_doc()),
			__("Raise Cap"),
			__("Raise"),
		),
	);
}
