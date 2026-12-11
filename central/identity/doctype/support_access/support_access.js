frappe.ui.form.on('Support Access', {
	refresh(frm) {
		const is_support = frappe.user.has_role(['System Manager', 'Support Operator'])
		const is_active =
			frm.doc.status === 'Accepted' &&
			frappe.datetime.str_to_obj(frm.doc.access_allowed_till) > new Date()
		if (!is_support || !is_active) return

		if (frm.doc.site) {
			frm.add_custom_button(__('Log in as Administrator'), async () => {
				const response = await frm.call({ doc: frm.doc, method: 'open_site', freeze: true })
				if (response.message) window.open(response.message, '_blank')
			})
		}
		frm.add_custom_button(__('Revoke'), () => {
			frappe.confirm(__('End support access to {0} now?', [frm.doc.server]), async () => {
				await frm.call({ doc: frm.doc, method: 'revoke', freeze: true })
				frm.reload_doc()
			})
		})
	},
})
