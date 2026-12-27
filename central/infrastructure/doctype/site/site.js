frappe.ui.form.on('Site', {
	refresh(form) {
		if (form.is_new()) return
		if (form.doc.rename_error)
			form.set_intro(frappe.utils.escape_html(form.doc.rename_error), 'red')
		show_trial_intro(form)
		if (!frappe.user.has_role('System Manager')) return

		add_trial_actions(form)

		form.add_custom_button(
			__('Check Readiness'),
			async () => {
				const response = await form.call('check_readiness')
				frappe.show_alert(
					{
						message: response.message ? __('The site answers') : __('The site does not answer'),
						indicator: response.message ? 'green' : 'orange',
					},
					5,
				)
				form.reload_doc()
			},
			__('Site'),
		)
		form.add_custom_button(
			__('Open as Administrator'),
			() =>
				frappe.confirm(
					__('Open this site as Administrator? The login is recorded on the site and its server, and the team sees it in its activity.'),
					async () => {
						const response = await form.call({ method: 'open_as_administrator', freeze: true })
						if (response.message) window.open(response.message, '_blank')
					},
				),
			__('Site'),
		)

		const is_rename_stopped = !form.doc.rename_task || ['failed', 'killed'].includes(form.doc.rename_status)
		if (form.doc.rename_error && is_rename_stopped)
			form.add_custom_button(__('Retry Site Rename'), () => {
				form.call('retry_subdomain_rename').then(() => form.reload_doc())
			})
	},
})

function show_trial_intro(form) {
	const { trial_state, trial_ends_on, trial_deletes_on, trial_error } = form.doc
	if (trial_error) return form.set_intro(frappe.utils.escape_html(trial_error), 'red')
	if (trial_state === 'Active')
		form.set_intro(__('Free trial. It ends on {0}, and then the site closes. Server access is locked until the trial converts.', [frappe.datetime.str_to_user(trial_ends_on)]), 'blue')
	if (trial_state === 'Ended')
		form.set_intro(__('Trial ended. The site is closed (maintenance mode) and the server is deleted on {0}. The server keeps running, so operators can reach it. Server access is locked for the customer until the trial converts.', [frappe.datetime.str_to_user(trial_deletes_on)]), 'orange')
}

function add_trial_actions(form) {
	const state = form.doc.trial_state
	if (['Active', 'Ended'].includes(state))
		form.add_custom_button(
			__('Extend Trial'),
			() =>
				frappe.prompt(
					{ fieldname: 'days', fieldtype: 'Int', label: __('Days to add'), reqd: 1, default: 7 },
					({ days }) => form.call('extend_trial', { days }).then(() => form.reload_doc()),
					__('Extend Trial'),
					__('Extend'),
				),
			__('Trial'),
		)
	if (['Active', 'Ended'].includes(state))
		form.add_custom_button(
			__('Convert Trial'),
			() =>
				frappe.confirm(
					__('Convert this trial now? Billing starts on the paid plan, without a payment method, and a closed site opens again.'),
					() => form.call('convert_trial').then(() => form.reload_doc()),
				),
			__('Trial'),
		)
	if (state === 'Active')
		form.add_custom_button(
			__('End Trial Now'),
			() =>
				frappe.confirm(__('End this trial now? The site closes today.'), () =>
					form.call('end_trial_now').then(() => form.reload_doc()),
				),
			__('Trial'),
		)
	if (state === 'Ended' && form.doc.trial_site_closed && !form.doc.trial_backup_taken_on)
		form.add_custom_button(
			__('Keep Backup Now'),
			() =>
				form.call('keep_trial_backup').then(() => {
					frappe.show_alert({
						message: __('Backup queued. Backup Taken On shows when Central asked Pilot for it.'),
						indicator: 'blue',
					})
					form.reload_doc()
				}),
			__('Trial'),
		)
	if (state === 'Deleted' && form.doc.trial_backup_deletes_on)
		form.add_custom_button(
			__('Keep Backup Longer'),
			() =>
				frappe.prompt(
					{ fieldname: 'days', fieldtype: 'Int', label: __('Days to add'), reqd: 1, default: 30 },
					({ days }) => form.call('keep_trial_backup_longer', { days }).then(() => form.reload_doc()),
					__('Keep Backup Longer'),
					__('Keep'),
				),
			__('Trial'),
		)
	if (state === 'Deleted' && form.doc.trial_backup_deletes_on)
		form.add_custom_button(
			__('Delete Backup Now'),
			() =>
				frappe.confirm(
					__("Delete this trial's backup now? It cannot be restored, and the site's address is free for others."),
					() => form.call('delete_trial_backup').then(() => form.reload_doc()),
				),
			__('Trial'),
		)
	if (form.doc.trial_error)
		form.add_custom_button(
			__('Retry Trial Step'),
			() => form.call('retry_trial_step').then(() => form.reload_doc()),
			__('Trial'),
		)
}
