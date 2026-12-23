// Copyright (c) 2026, frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on('Provider Webhook Event', {
	refresh(frm) {
		if (frm.doc.status !== 'Dead' || !frm.doc.body) return
		frm.add_custom_button(__('Send Again'), async () => {
			await frm.call('replay')
			frm.reload_doc()
		})
	},
})
