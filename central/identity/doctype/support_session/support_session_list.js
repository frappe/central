frappe.listview_settings["Support Session"] = {
	add_fields: ["ended_at", "expires_at"],
	get_indicator(doc) {
		if (doc.ended_at) {
			return [__("Ended"), "gray", "ended_at,is,set"];
		}
		if (frappe.datetime.str_to_obj(doc.expires_at) <= frappe.datetime.now_datetime(true)) {
			return [__("Expired"), "gray", "ended_at,is,not set"];
		}
		return [__("Open"), "green", "ended_at,is,not set"];
	},
};
