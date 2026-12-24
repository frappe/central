// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

frappe.ui.form.on("Payment Gateway", {
	refresh(frm) {
		show_routing(frm);
		// A PayPal gateway that settles through Razorpay has no webhook of its own.
		const via_razorpay = frm.doc.adapter_key === "Paypal" && frm.doc.paypal_settlement_mode === "Via Razorpay";
		if (frm.is_new() || via_razorpay) return;

		show_site_config_keys(frm);
		const group = __("Webhook Events");
		frm.add_custom_button(__("Pull"), () => run(frm, "pull_webhook_events"), group);
		frm.add_custom_button(__("Update"), () => run(frm, "update_webhook_events"), group);
	},
});

function run(frm, method) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the gateway first."));
		return;
	}
	frm.call({ method, doc: frm.doc, freeze: true }).then(({ message }) => {
		frm.reload_doc();
		show_report(message);
	});
}

function reregister(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the gateway first."));
		return;
	}
	const message = frm.doc.webhook_endpoint_id
		? __(
				"Create a new webhook endpoint with a new signing secret? The current endpoint is not deleted at the gateway. Its events will fail the signature check until you remove it."
			)
		: __("Register a webhook endpoint at the gateway for this site?");
	frappe.confirm(message, () =>
		frm.call({ method: "revalidate_and_register_webhook", doc: frm.doc, freeze: true }).then(({ message: result }) => {
			frm.reload_doc();
			if (result?.registered) {
				frappe.show_alert({ message: __("Webhook {0} registered", [result.webhook_endpoint_id]), indicator: "green" });
			} else {
				frappe.msgprint({
					title: __("Webhook Not Registered"),
					indicator: "orange",
					message: __("No new endpoint was registered, so the current one is kept."),
				});
			}
		})
	);
}

// Site config sets the webhook secret, so the same check proves the keys and registers nothing.
function validate_keys(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the gateway first."));
		return;
	}
	frappe.confirm(__("Check the keys with the gateway? Site config sets the webhook secret, so no webhook endpoint is registered."), () =>
		frm.call({ method: "revalidate_and_register_webhook", doc: frm.doc, freeze: true }).then(() => {
			frm.reload_doc();
			frappe.show_alert({ message: __("Keys validated"), indicator: "green" });
		})
	);
}

function show_report(report) {
	if (!report) return;
	const problems = [];
	if (!report.is_active) problems.push(__("The endpoint is disabled at the gateway."));
	if (!report.url_matches) {
		problems.push(__("The endpoint sends events to another URL. Central expects {0}.", [report.expected_url]));
	}
	if (report.missing.length) {
		problems.push(__("Missing events: {0}. Use Update Webhook Events.", [report.missing.join(", ")]));
	}
	frappe.msgprint({
		title: __("Webhook Events"),
		indicator: problems.length ? "orange" : "green",
		message: problems.length
			? problems.map((line) => frappe.utils.escape_html(line)).join("<br>")
			: __("The endpoint is active and sends every event Central needs."),
	});
}

// A key that site config sets is read from there, so its field here cannot be used. Central
// does not register a webhook while site config sets its secret.
function show_site_config_keys(frm) {
	frm.call({ method: "get_site_config_keys", doc: frm.doc }).then(({ message: keys }) => {
		Object.entries(keys || {}).forEach(([field, config_key]) => {
			frm.set_df_property(field, "read_only", 1);
			frm.set_df_property(
				field,
				"description",
				__("Read from site config key {0}. Change it there. When you remove it from site config, a key stored here earlier is read again.", [config_key])
			);
		});
		if (keys?.webhook_secret) {
			frm.add_custom_button(__("Validate Keys"), () => validate_keys(frm));
			return;
		}
		const label = frm.doc.webhook_endpoint_id ? __("Re-register Webhook") : __("Register Webhook");
		frm.add_custom_button(label, () => reregister(frm));
	});
}

// Where new auto-pay setups go now, after the saved pauses of every gateway.
function show_routing(frm) {
	const wrapper = frm.fields_dict.routing_preview.$wrapper;
	wrapper.empty();
	if (frm.is_new()) return;
	frm.call({ method: "get_routing_preview", doc: frm.doc }).then(({ message: routes }) => {
		if (!routes?.length) return;
		const rows = routes
			.map(
				(route) => `<tr>
					<td>${frappe.utils.escape_html(route.currency)}</td>
					<td>${frappe.utils.escape_html(route.network)}</td>
					<td>${route.gateway ? frappe.utils.escape_html(route.gateway) : __("Not offered")}</td>
				</tr>`
			)
			.join("");
		wrapper.html(`<p class="text-muted small">${__("Where new auto-pay setups go now. Save to see a change.")}</p>
			<table class="table table-bordered table-sm">
				<thead><tr><th>${__("Currency")}</th><th>${__("Network")}</th><th>${__("Gateway")}</th></tr></thead>
				<tbody>${rows}</tbody>
			</table>`);
	});
}
