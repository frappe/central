frappe.listview_settings['Support Access'] = {
	add_fields: ['status', 'access_allowed_till'],
	get_indicator(doc) {
		const colors = {
			Pending: 'orange',
			Accepted: 'green',
			Rejected: 'red',
			Revoked: 'gray',
			Expired: 'gray',
		}
		const is_past =
			doc.status === 'Accepted' &&
			frappe.datetime.str_to_obj(doc.access_allowed_till) <= new Date()
		const status = is_past ? 'Expired' : doc.status
		return [__(status), colors[status], `status,=,${doc.status}`]
	},
}
