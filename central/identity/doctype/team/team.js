frappe.ui.form.on("Team", {
	refresh(frm) {
		if (frm.is_new()) {
			return;
		}

		const actions = __("Actions");
		const is_operator = frappe.user.has_role("System Manager");
		if (is_operator || frappe.user.has_role("Support Operator")) {
			frm.add_custom_button(__("Billing Summary"), () =>
				frappe.set_route("query-report", "Billing Lookup", { team: frm.doc.name }),
			);
			frm.add_custom_button(__("Sync to Helpdesk"), () => sync_helpdesk_customer(frm), actions);
			if (is_operator || frm.doc.status === "Active") {
				frm.add_custom_button(
					__("Impersonate Team Owner"),
					() => impersonate_team_owner(frm, is_operator),
					actions,
				);
			}
		}
		if (!frm.has_perm("write")) {
			return;
		}

		frm.add_custom_button(__("Invite Member"), () => {
			const dialog = new frappe.ui.Dialog({
				title: __("Invite Member"),
				fields: [
					{ fieldname: "email", fieldtype: "Data", label: __("Email"), reqd: 1 },
					{
						fieldname: "role",
						fieldtype: "Link",
						label: __("Team Role"),
						options: "Team Role",
						reqd: 1,
					},
				],
				primary_action_label: __("Invite"),
				primary_action(values) {
					frappe
						.call("central.api.teams.invite_team_member", { team: frm.doc.name, ...values })
						.then(() => {
							dialog.hide();
							frappe.show_alert({
								message: __("Invitation created"),
								indicator: "green",
							});
						});
				},
			});
			dialog.show();
		}, actions);

		if (is_operator) {
			frm.add_custom_button(__("Grant Credit"), () => grant_credit(frm), actions);
			frm.add_custom_button(__("Adjust Credit"), () => adjust_credit(frm), actions);
			frm.add_custom_button(__("Cut Invoice Now"), () => cut_invoice(frm), actions);
			frm.add_custom_button(
				__("Waive Charges"),
				() => frappe.new_doc("Billing Waiver", { team: frm.doc.name }),
				actions,
			);
			if (frm.doc.status === "Active") {
				add_in_app_billing_action(frm, actions);
				frm.add_custom_button(__("Suspend Team"), () => suspend_team(frm), actions);
				frm.add_custom_button(__("Archive Team"), () => archive_team(frm), actions);
			}
			if (frm.doc.status === "Suspended") {
				frm.add_custom_button(__("Unsuspend Team"), () => unsuspend_team(frm), actions);
			}
			if (frm.doc.status === "Archived") {
				frm.add_custom_button(__("Restore Team"), () => restore_team(frm), actions);
			}
		}
	},
});

function add_in_app_billing_action(frm, actions) {
	const team = frappe.utils.escape_html(frm.doc.team_name);
	const is_on = Boolean(frm.doc.allow_in_app_billing);
	const label = is_on ? __("Disable In-App Cloud Billing") : __("Enable In-App Cloud Billing");
	const question = is_on
		? __(
				"Stop all sites of {0} from changing its billing?",
				[team],
			)
		: __(
				"Let System Managers on the sites of {0} change its billing?",
				[team],
			);

	frm.add_custom_button(
		label,
		() =>
			frappe.confirm(question, async () => {
				await frappe.call({
					method: "central.api.teams.set_in_app_billing",
					args: { team: frm.doc.name, enabled: is_on ? 0 : 1 },
					freeze: true,
				});
				await frm.reload_doc();
				frappe.show_alert({
					message: is_on
						? __("In-app cloud billing is off for the team")
						: __("In-app cloud billing is on for the team"),
					indicator: "green",
				});
			}),
		actions,
	);
}

function sync_helpdesk_customer(frm) {
	frm.call("sync_helpdesk_customer", {}, () => {
		frappe.show_alert({ message: __("Team synced to Helpdesk"), indicator: "green" }, 5);
	});
}

function impersonate_team_owner(frm, is_operator) {
	const access = is_operator
		? __("You act as the owner. Your changes apply to this team.")
		: __("You can view this team for two hours. You cannot change anything.");
	frappe.prompt(
		[
			{ fieldtype: "HTML", options: `<p class="text-muted">${access}</p>` },
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Reason"),
				reqd: 1,
				description: __("Recorded on the team for staff. The owner does not see it."),
			},
			{
				fieldname: "notify_owner",
				fieldtype: "Check",
				label: __("Email the owner"),
				default: 1,
				description: __(
					"Tell the owner that support opened their team. Clear this only when the owner must not know, such as during an abuse review.",
				),
			},
		],
		async ({ reason, notify_owner }) => {
			const response = await frappe.call({
				method: "central.api.teams.impersonate_team_owner",
				args: { team: frm.doc.name, reason, notify_owner },
				freeze: true,
			});
			// The console suggests this reason when the operator opens a server.
			sessionStorage.setItem("central.console.supportReason", reason);
			window.location.assign(response.message.url);
		},
		__("Impersonate Team Owner"),
		__("Open console"),
	);
}

function suspend_team(frm) {
	frappe.prompt(
		[
			{
				fieldtype: "HTML",
				options: `<p class="text-muted">${__(
					"Use this for abuse, fraud or a legal hold. Unpaid invoices go through dunning, which keeps billing open so the customer can pay.",
				)}</p>`,
			},
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Reason"),
				reqd: 1,
				description: __("Recorded on the team for staff. The owner's email does not include it."),
			},
		],
		async ({ reason }) => {
			await frappe.call({
				method: "central.api.teams.suspend_team",
				args: { team: frm.doc.name, reason },
				freeze: true,
				freeze_message: __("Stopping servers…"),
			});
			frappe.show_alert({ message: __("Team suspended"), indicator: "orange" }, 5);
			frm.reload_doc();
		},
		__("Suspend {0}?", [frm.doc.team_name]),
		__("Suspend"),
	);
}

function unsuspend_team(frm) {
	frappe.confirm(
		__("Unsuspend {0}? Members can open it again. Its servers stay stopped.", [frm.doc.team_name]),
		async () => {
			await frappe.call({
				method: "central.api.teams.unsuspend_team",
				args: { team: frm.doc.name },
				freeze: true,
			});
			frappe.show_alert({ message: __("Team unsuspended"), indicator: "green" }, 5);
			frm.reload_doc();
		},
	);
}

function restore_team(frm) {
	frappe.confirm(
		__("Restore {0}? Its members can open it again. Its AI keys stay revoked.", [frm.doc.team_name]),
		async () => {
			await frappe.call({
				method: "central.api.teams.restore_team",
				args: { team: frm.doc.name },
				freeze: true,
			});
			frappe.show_alert({ message: __("Team restored"), indicator: "green" }, 5);
			frm.reload_doc();
		},
	);
}

function archive_team(frm) {
	frappe.confirm(
		__("Archive {0}? Every member loses access. The records stay.", [frm.doc.team_name]),
		async () => {
			await frappe.call({
				method: "central.api.teams.archive_team",
				args: { team: frm.doc.name },
				freeze: true,
				freeze_message: __("Archiving…"),
			});
			frappe.show_alert({ message: __("Team archived"), indicator: "orange" }, 5);
			frm.reload_doc();
		},
	);
}

function cut_invoice(frm) {
	frappe.prompt(
		[
			{
				fieldtype: "HTML",
				options: `<p class="text-muted">${__(
					"Bills this team now for the days of this month that no invoice bills or forgives yet, up to today. Credits pay first, then the saved payment method is charged today. The month-end invoice bills the rest of the month.",
				)}</p>`,
			},
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Reason"),
				reqd: 1,
				description: __("Recorded on the invoice for staff, for example the ticket number."),
			},
		],
		async ({ reason }) => {
			const { message } = await frappe.call({
				method: "central.billing.api.admin.corrections.cut_invoice",
				args: { team: frm.doc.name, reason },
				freeze: true,
				freeze_message: __("Cutting the invoice…"),
			});
			if (!message.invoice) {
				frappe.msgprint(
					__(
						"This team has nothing to bill for the days of this month that no invoice bills or forgives yet, up to today.",
					),
				);
				return;
			}
			frappe.show_alert({ message: __("Invoice {0} cut", [message.invoice]), indicator: "green" }, 5);
			frappe.set_route("Form", "Invoice", message.invoice);
		},
		__("Cut Invoice Now"),
		__("Cut Invoice"),
	);
}

function grant_credit(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Grant Credit"),
		fields: [
			{ fieldname: "amount", fieldtype: "Float", label: __("Amount"), reqd: 1,
				description: __("In the team's billing currency.") },
			{ fieldname: "validity_days", fieldtype: "Int", label: __("Validity (Days)"), reqd: 1, default: 60 },
			{ fieldname: "note", fieldtype: "Data", label: __("Note"), reqd: 1, default: __("Beta credit") },
		],
		primary_action_label: __("Grant"),
		primary_action(values) {
			frappe.confirm(
				__("Grant {0} credit to {1}? It replaces the welcome credit.", [values.amount, frm.doc.team_name]),
				() =>
					frappe
						.call("central.signups.credit.grant_credit", { team: frm.doc.name, ...values })
						.then(() => {
							dialog.hide();
							frappe.show_alert({ message: __("Credit granted"), indicator: "green" });
						}),
			);
		},
	});
	dialog.show();
}

async function adjust_credit(frm) {
	const { message } = await frappe.db.get_value("Billing Profile", frm.doc.name, "currency");
	const currency = message?.currency;
	if (!currency) {
		frappe.msgprint(__("This team has no billing currency yet. Ask the customer to complete the billing details."));
		return;
	}
	const money = (amount) => format_currency(amount, currency);
	const dialog = new frappe.ui.Dialog({
		title: __("Adjust Credit"),
		fields: [
			{
				fieldname: "entry_type",
				fieldtype: "Select",
				label: __("Type"),
				options: ["Credit", "Debit"],
				default: "Credit",
				reqd: 1,
				description: __("Credit adds to the wallet. Debit takes from it."),
			},
			{
				fieldname: "amount",
				fieldtype: "Float",
				label: __("Amount ({0})", [currency]),
				reqd: 1,
				description: __("Credit added here does not expire."),
			},
			{
				fieldname: "note",
				fieldtype: "Small Text",
				label: __("Reason"),
				reqd: 1,
				description: __("Recorded on the ledger entry, for example the ticket number."),
			},
		],
		primary_action_label: __("Adjust"),
		primary_action(values) {
			if (values.amount <= 0) {
				frappe.msgprint(__("Enter an amount greater than zero."));
				return;
			}
			const question =
				values.entry_type === "Credit"
					? __("Add {0} to the wallet of {1}?", [money(values.amount), frm.doc.team_name])
					: __("Take {0} from the wallet of {1}?", [money(values.amount), frm.doc.team_name]);
			frappe.confirm(question, async () => {
				const response = await frappe.call({
					method: "central.billing.api.admin.teams.adjust_team_credits",
					args: { team: frm.doc.name, currency, ...values },
					freeze: true,
				});
				dialog.hide();
				frappe.show_alert(
					{
						message: __("Wallet balance is now {0}", [money(response.message.new_balance)]),
						indicator: "green",
					},
					7,
				);
				frm.reload_doc();
			});
		},
	});
	dialog.show();
}
