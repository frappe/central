// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

const CORRECTIONS_API = "central.billing.api.admin.corrections";

frappe.ui.form.on("Invoice", {
	refresh(frm) {
		central.billing.add_accounting_sync_actions(frm);
		if (is_settleable(frm.doc)) {
			frm.add_custom_button(__("Settle Now"), () => settle_now(frm));
		}
		if (["Outstanding", "Overdue"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Cancel"), () =>
				ask_reason(frm, __("Cancel Invoice"), "cancel_invoice", __("Invoice cancelled"))
			);
		}
		if (frm.doc.status === "Paid" && frm.doc.invoice_type === "Billable") {
			frm.add_custom_button(__("Refund Part"), () => refund_part(frm));
			frm.add_custom_button(__("Cancel and Refund"), () =>
				ask_reason(
					frm,
					__("Cancel and Refund"),
					"cancel_and_refund",
					__("Cancelled. Refunds and the credit note are under way.")
				)
			);
		}
		if (frm.doc.__onload?.failed_refunds) {
			frm.add_custom_button(__("Retry Failed Refunds"), () =>
				frappe
					.call({
						method: `${CORRECTIONS_API}.retry_failed_refunds`,
						args: { invoice: frm.doc.name },
						freeze: true,
					})
					.then(({ message }) => {
						frappe.show_alert({
							message: __("Trying {0} refund(s) again", [message.retried]),
							indicator: "blue",
						});
						frm.reload_doc();
					})
			);
		}
	},
});

function ask_reason(frm, title, method, done_message) {
	frappe.prompt(
		[{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 }],
		({ reason }) =>
			frappe
				.call({
					method: `${CORRECTIONS_API}.${method}`,
					args: { invoice: frm.doc.name, reason },
					freeze: true,
				})
				.then(() => {
					frappe.show_alert({ message: done_message, indicator: "green" });
					frm.reload_doc();
				}),
		title,
		__("Confirm")
	);
}

function refund_part(frm) {
	const left = frm.doc.__onload?.refundable || 0;
	const card = frm.doc.__onload?.card_refundable || 0;
	const currency = frm.doc.currency;
	frappe.prompt(
		[
			{
				fieldname: "amount",
				fieldtype: "Currency",
				options: "currency",
				label: __("Amount, GST included"),
				reqd: 1,
				description: __("Less than {0}, what is left of this invoice.", [format_currency(left, currency)]),
			},
			{
				fieldname: "destination",
				fieldtype: "Select",
				label: __("Refund to"),
				options: [
					{ value: "Wallet", label: __("Wallet") },
					{ value: "Source", label: __("Card or UPI that paid") },
				],
				default: "Wallet",
				reqd: 1,
				description: card
					? __("The card or UPI can take back up to {0}.", [format_currency(card, currency)])
					: __("No card or UPI paid this invoice, so it goes to the wallet."),
			},
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
		],
		(values) =>
			frappe
				.call({
					method: `${CORRECTIONS_API}.refund_part`,
					args: { invoice: frm.doc.name, ...values },
					freeze: true,
				})
				.then(() => {
					frappe.show_alert({ message: __("Refund under way, with its credit note"), indicator: "green" });
					frm.reload_doc();
				}),
		__("Refund Part of the Invoice"),
		__("Refund")
	);
}

// An issued unpaid invoice with an amount due. The server checks again, and refuses a charge in flight.
function is_settleable(doc) {
	return (
		["Outstanding", "Overdue"].includes(doc.status) &&
		doc.due_date &&
		doc.expected_collection > 0
	);
}

function settle_now(frm) {
	frappe
		.call({
			method: `${CORRECTIONS_API}.get_settle_options`,
			type: "GET",
			args: { invoice: frm.doc.name },
			freeze: true,
		})
		.then(({ message }) => open_settle_dialog(frm, message));
}

function open_settle_dialog(frm, options) {
	const due = format_currency(options.due, options.currency);
	const chargeable = options.methods.filter((method) => method.is_chargeable);
	const refused = options.methods.filter((method) => !method.is_chargeable);
	const choices = chargeable.map((method) => ({
		value: method.name,
		label: `${method.label} (${method.gateway})`,
	}));
	if (options.wallet_balance >= options.due) {
		choices.push({
			value: "wallet",
			label: __("Wallet ({0})", [
				format_currency(options.wallet_balance, options.currency),
			]),
		});
	}
	const notes = refused.map(
		(method) =>
			`<li>${frappe.utils.escape_html(method.label)}: ${frappe.utils.escape_html(method.reason)}</li>`,
	);
	if (options.wallet_balance < options.due) {
		notes.push(
			`<li>${__("Wallet: {0}, less than the amount due", [format_currency(options.wallet_balance, options.currency)])}</li>`,
		);
	}

	const dialog = new frappe.ui.Dialog({
		title: __("Settle {0} now", [frm.doc.name]),
		fields: [
			{
				fieldtype: "HTML",
				options: `<p>${__("Amount due: {0}. The invoice is Paid when the gateway confirms the charge.", [due])}</p>`,
			},
			{
				fieldname: "payment_method",
				fieldtype: "Select",
				label: __("Pay with"),
				options: choices,
				reqd: 1,
			},
			{
				fieldtype: "HTML",
				options: notes.length
					? `<p class="text-muted">${__("Cannot be used now")}</p><ul class="text-muted">${notes.join("")}</ul>`
					: "",
			},
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Reason"),
				reqd: 1,
			},
		],
		primary_action_label: __("Settle Now"),
		primary_action: ({ payment_method, reason }) =>
			frappe
				.call({
					method: `${CORRECTIONS_API}.settle_invoice`,
					args: { invoice: frm.doc.name, payment_method, reason },
					freeze: true,
					freeze_message: __("Settling the invoice"),
				})
				.then(({ message }) => {
					dialog.hide();
					frappe.msgprint({
						title: __("Settle Now"),
						message: settle_outcome(message),
					});
					frm.reload_doc();
				}),
	});
	if (!choices.length) {
		dialog.get_primary_btn().prop("disabled", true);
	}
	dialog.show();
}

function settle_outcome(result) {
	if (result.status === "Paid") return __("Paid from the wallet.");
	if (result.charged)
		return __(
			"Charged. Payment Attempt {0} is {1}; the invoice is Paid when the webhook arrives.",
			[result.attempt, result.status],
		);
	if (result.reason === "gateway_hold")
		return __("The gateway holds the charge until {0}. Payment Attempt {1}.", [
			result.hold_until,
			result.attempt,
		]);
	return __("Not charged: {0}. Payment Attempt {1}.", [
		result.failure_code || result.reason || __("refused"),
		result.attempt || "-",
	]);
}
