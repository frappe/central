frappe.ui.form.on("Support Session", {
	refresh(frm) {
		const is_open =
			!frm.doc.ended_at &&
			frappe.datetime.str_to_obj(frm.doc.expires_at) > frappe.datetime.now_datetime(true);
		const can_end =
			frm.doc.operator === frappe.session.user || frappe.user.has_role("System Manager");
		if (!is_open || !can_end) {
			return;
		}

		frm.add_custom_button(__("End Session"), () => {
			frappe.confirm(__("End this support session? The operator loses access to the team."), () =>
				frm.call("end").then(() => frm.reload_doc()),
			);
		});
	},
});
