frappe.listview_settings["Affiliate"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const colors = { Active: "green", Paused: "orange", Disabled: "red" };
		return [__(doc.status), colors[doc.status], `status,=,${doc.status}`];
	},
};
