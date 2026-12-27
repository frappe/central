// Copyright (c) 2026, Frappe and contributors
// For license information, please see license.txt

// Preview and Send Now (Sync Customer and Sync Status on Billing Profile) for the forms whose records go to the
// accounting system: Billing Profile, Credit Ledger Entry and Invoice. The server decides what is sent.
frappe.provide("central.billing");

central.billing.ACCOUNTING_API = "central.billing.api.admin.accounting";
const ERROR_PREVIEW_LENGTH = 160;

central.billing.add_accounting_sync_actions = function (frm) {
	// The server offers it to operators only, and only while the sync is not Off.
	if (frm.is_new() || !frm.doc.__onload?.accounting_sync_actions) return;
	const group = __("Accounting");
	frm.add_custom_button(__("Preview"), () => preview_accounting_sync(frm), group);
	if (frm.doctype === "Billing Profile") {
		// A team needs no subscription or invoice to get its customer, address and contact.
		frm.add_custom_button(__("Sync Customer"), () => confirm_accounting_sync(frm));
		frm.add_custom_button(__("Sync Status"), () => show_accounting_status(frm), group);
	} else {
		frm.add_custom_button(__("Send Now"), () => confirm_accounting_sync(frm), group);
	}
	if (frm.doc.pdf_url || frm.doc.receipt_url) {
		frm.add_custom_button(__("Fetch PDF Again"), () => fetch_pdf_again(frm), group);
	}
	if (frm.doctype === "Billing Profile" && !frm.doc.profile_id) {
		frm.add_custom_button(__("Use Existing Customer"), () => use_existing_customer(frm), group);
	}
};

// After a print format change, the kept PDF is dropped and the next download renders it again.
function fetch_pdf_again(frm) {
	frappe
		.call({
			method: `${central.billing.ACCOUNTING_API}.fetch_pdf_again`,
			args: { doctype: frm.doctype, name: frm.docname },
			freeze: true,
		})
		.then(() => {
			frappe.show_alert({ message: __("The next download renders the PDF again"), indicator: "green" });
			frm.reload_doc();
		});
}

// When a team matches more than one customer, the operator names the one to use.
function use_existing_customer(frm) {
	frappe.prompt(
		[
			{
				fieldname: "customer",
				fieldtype: "Data",
				label: __("Customer in the accounting system"),
				description: __("Its ID, as the accounting system shows it. Its currency must be the team's."),
				reqd: 1,
			},
		],
		({ customer }) =>
			frappe
				.call({
					method: `${central.billing.ACCOUNTING_API}.use_existing_customer`,
					args: { team: frm.docname, customer: customer.trim() },
					freeze: true,
				})
				.then(() => {
					frappe.show_alert({ message: __("The team now uses {0}", [customer]), indicator: "green" });
					frm.reload_doc();
				}),
		__("Use Existing Customer"),
		__("Use")
	);
}

function preview_accounting_sync(frm) {
	frappe
		.call({
			method: `${central.billing.ACCOUNTING_API}.preview_accounting_sync`,
			type: "GET",
			args: { doctype: frm.doctype, name: frm.docname },
			freeze: true,
		})
		.then(({ message }) => {
			const sections = Object.entries(message || {})
				.map(
					([title, payload]) => `<h5>${frappe.utils.escape_html(title)}</h5>
					<pre>${frappe.utils.escape_html(JSON.stringify(payload, null, 2))}</pre>`
				)
				.join("");
			frappe.msgprint({ title: __("What Send Now would post"), wide: true, message: sections });
		});
}

// What of the team is not in the accounting system yet, with a send for each record and for all.
function show_accounting_status(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Accounting Sync Status of {0}", [frm.docname]),
		size: "large",
		fields: [{ fieldname: "status", fieldtype: "HTML" }],
		primary_action_label: __("Send All Pending"),
		primary_action: () =>
			send_from_status(
				dialog,
				frm,
				"Billing Profile",
				frm.docname,
				"pending",
				__(
					"Send every pending record of {0} to the accounting system now, up to 20 steps at a time? Central does not delete what it makes there.",
					[frm.docname]
				)
			),
	});
	dialog.$wrapper.on("click", "[data-send-doctype]", (event) => {
		const { sendDoctype, sendName } = event.currentTarget.dataset;
		send_from_status(dialog, frm, sendDoctype, sendName, "record", send_confirmation(sendDoctype, sendName));
	});
	dialog.show();
	load_accounting_status(dialog, frm);
}

function load_accounting_status(dialog, frm, outcome) {
	dialog.fields_dict.status.$wrapper.html(`<p class="text-muted">${__("Loading")}</p>`);
	frappe
		.call({
			method: `${central.billing.ACCOUNTING_API}.get_accounting_status`,
			type: "GET",
			args: { team: frm.docname },
		})
		.then(({ message }) => {
			dialog.fields_dict.status.$wrapper.html(send_outcome_html(outcome) + accounting_status_html(message, frm.docname));
		});
}

function send_from_status(dialog, frm, doctype, name, scope, confirmation) {
	confirm_and_send(doctype, name, scope, confirmation, (outcome) => {
		load_accounting_status(dialog, frm, outcome);
		frm.reload_doc();
	});
}

function send_outcome_html(outcome) {
	if (!outcome) return "";
	const escape = frappe.utils.escape_html;
	if (outcome.failed) {
		return `<div class="alert alert-danger text-break">${escape(__("Stopped at {0}: {1}", [outcome.failed, outcome.error]))}</div>`;
	}
	return `<div class="alert alert-success">${escape(__("Sent {0} steps.", [outcome.sent.length]))}</div>`;
}

function accounting_status_html({ customer, top_ups, invoices, refunds }, team) {
	const escape = frappe.utils.escape_html;
	const send = (doctype, name) =>
		`<button class="btn btn-xs btn-default" data-send-doctype="${escape(doctype)}" data-send-name="${escape(name)}">${__("Send")}</button>`;
	const link = (doctype, name) => `<a href="/app/${frappe.router.slug(doctype)}/${encodeURIComponent(name)}">${escape(name)}</a>`;
	const table = (title, headers, rows) => {
		if (!rows.length) return `<h5>${escape(title)}</h5><p class="text-muted">${__("Nothing pending")}</p>`;
		const head = headers.map((header) => `<th>${escape(header)}</th>`).join("") + "<th></th>";
		const body = rows.map((cells) => `<tr>${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("");
		return `<h5>${escape(title)}</h5><table class="table table-bordered"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
	};
	const money = (amount, currency) => escape(format_currency(amount, currency));
	// A raw error from the accounting system can be long JSON: show its start, and all of it on hover.
	const error_text = (error) =>
		error
			? `<span class="text-break" title="${escape(error)}">${escape(
					error.length > ERROR_PREVIEW_LENGTH ? `${error.slice(0, ERROR_PREVIEW_LENGTH)}…` : error
			  )}</span>`
			: "";

	let customer_state = customer.is_sent ? __("Sent as {0}", [customer.customer]) : __("Not sent");
	if (!customer.is_sent && !customer.is_sync_allowed) customer_state = __("Not sent: billing details are incomplete, or the team is internal or a staging trial");
	const customer_send = !customer.is_sent && customer.is_sync_allowed ? send("Billing Profile", team) : "";

	return [
		`<h5>${__("Customer")}</h5><p>${escape(customer_state)} ${customer_send}</p>`,
		table(
			__("Top-ups without an advance"),
			[__("Entry"), __("Amount"), __("Paid On")],
			top_ups.map((row) => [
				link("Credit Ledger Entry", row.name),
				money(row.amount, row.currency),
				escape(frappe.datetime.str_to_user(row.created_at)),
				send("Credit Ledger Entry", row.name),
			])
		),
		table(
			__("Paid invoices without a Sales Invoice"),
			[__("Invoice"), __("Period"), __("Total"), __("Last Error")],
			invoices.map((row) => [
				link("Invoice", row.name),
				escape(`${frappe.datetime.str_to_user(row.period_start)} - ${frappe.datetime.str_to_user(row.period_end)}`),
				money(row.total, row.currency),
				error_text(row.erpnext_sync_error),
				send("Invoice", row.name),
			])
		),
		table(
			__("Invoices with refund steps to send"),
			[__("Invoice")],
			refunds.map((name) => [link("Invoice", name), send("Invoice", name)])
		),
	].join("");
}

function confirm_accounting_sync(frm) {
	confirm_and_send(frm.doctype, frm.docname, "record", send_confirmation(frm.doctype, frm.docname), (outcome) => {
		frappe.msgprint({
			title: __("Sent"),
			message: `<pre>${frappe.utils.escape_html(JSON.stringify(outcome, null, 2))}</pre>`,
		});
		frm.reload_doc();
	});
}

function send_confirmation(doctype, name) {
	return doctype === "Billing Profile"
		? __(
				"Send the customer, address and contact of {0} to the accounting system now? Central does not delete what it makes there.",
				[name]
		  )
		: __(
				"Send {0} to the accounting system now? The team's customer and its advances are sent first when they are missing. Central does not delete what it makes there.",
				[name]
		  );
}

// Every send asks first, because Central does not delete what it makes in the accounting system.
function confirm_and_send(doctype, name, scope, confirmation, on_done) {
	frappe.confirm(confirmation, () =>
		frappe
			.call({
				method: `${central.billing.ACCOUNTING_API}.send_to_accounting`,
				args: { doctype, name, scope },
				freeze: true,
				freeze_message: __("Sending to the accounting system"),
			})
			.then(({ message }) => on_done(message))
	);
}
