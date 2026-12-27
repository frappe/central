// Desk buttons for the Central → Atlas command path (central/api/servers.py). The
// server methods re-check capability (server:power / server:terminate) and that
// the server belongs to the team, so these buttons just call them by id.
frappe.ui.form.on("Virtual Machine", {
	refresh(frm) {
		if (frm.is_new()) return;

		const run = (label, method, indicator) =>
			frappe
				.call({
					method: `central.api.servers.${method}`,
					args: { team: frm.doc.team, resource_id: frm.doc.resource_id },
					freeze: true,
					freeze_message: __("{0}…", [label]),
				})
				.then((r) => {
					if (r.exc) return;
					frappe.show_alert(
						{ message: __("{0} requested: {1}", [label, r.message.status]), indicator },
						5,
					);
				});

		if (frm.doc.admin_domain_error) frm.set_intro(frappe.utils.escape_html(frm.doc.admin_domain_error), "red");
		else if (frm.doc.backup_key_error)
			frm.set_intro(
				__("Backup key change failed: {0}", [frappe.utils.escape_html(frm.doc.backup_key_error)]),
				"red",
			);
		else if (frm.doc.__onload?.is_access_locked)
			frm.set_intro(
				__("Free trial server. The customer has no SSH, console, Pilot or snapshots until the trial converts. Operators keep access."),
				"blue",
			);

		if (!frm.has_perm("write")) return;

		if (frappe.user.has_role("System Manager")) {
			if (frm.doc.admin_domain_error) {
				frm.add_custom_button(
					__("Retry Admin Domain"),
					async () => {
						await frm.call({ doc: frm.doc, method: "retry_admin_domain", freeze: true });
						await frm.reload_doc();
					},
					__("Server"),
				);
			}
			if (frm.doc.status === "Running" && frm.doc.gateway_url) {
				frm.add_custom_button(
					__("Open Bench as Administrator"),
					() =>
						frappe.prompt(
							[
								{
									fieldname: "reason",
									fieldtype: "Small Text",
									label: __("Reason"),
									reqd: 1,
									description: __("Recorded on the server for staff. The team does not see it."),
								},
								{
									fieldname: "notify_team",
									fieldtype: "Check",
									label: __("Email the team"),
									default: 1,
									description: __(
										"Tell the team that support opened this server. Clear this only when they must not know, such as during an abuse review. Pilot still logs the sign-in, without your name.",
									),
								},
							],
							async (args) => {
								const response = await frm.call({ doc: frm.doc, method: "open_bench_as_administrator", args, freeze: true });
								if (response.message) window.open(response.message, "_blank");
							},
							__("Open Bench as Administrator"),
							__("Open Pilot"),
						),
					__("Server"),
				);
			}
			if (frm.doc.status === "Running" && frm.doc.atlas_vm_id) {
				const openConsole = (mode) => {
					// Open the window inside the click, or the browser blocks the pop-up after the call.
					const tab = window.open("about:blank", `console-${frm.doc.resource_id}`, "popup,width=960,height=640");
					frappe
						.call({
							method: "central.api.servers.open_console",
							args: { team: frm.doc.team, resource_id: frm.doc.resource_id, mode },
							freeze: true,
						})
						.then((r) => {
							if (r.exc || !r.message?.url) return tab?.close();
							tab.location.href = r.message.url;
						})
						.catch(() => tab?.close());
				};
				frm.add_custom_button(__("SSH session"), () => openConsole("ssh"), __("Web Console"));
				frm.add_custom_button(__("Serial console (TTY)"), () => openConsole("tty"), __("Web Console"));
			}
			frm.add_custom_button(
				__("Revoke Pilot Access"),
				() =>
					frappe.confirm(__("Revoke every Pilot credential of {0}? Its Pilot can no longer reach Central.", [frm.doc.resource_id]), async () => {
						await frm.call({ doc: frm.doc, method: "revoke_pilot_access", freeze: true });
						frappe.show_alert({ message: __("Pilot access revoked"), indicator: "red" }, 5);
					}),
				__("Server"),
			);
		}

		if (frm.doc.atlas_vm_id && frm.doc.status !== "Terminated") {
			if (frappe.user.has_role("System Manager")) {
				frm.add_custom_button(__("Rescue mode"), async () => {
					const args = { team: frm.doc.team, resource_id: frm.doc.resource_id };
					const result = await frappe.call({
						method: "central.api.servers.get_rescue_state", args, type: "GET", freeze: true,
					});
					if (result.exc || !result.message) return;
					const state = result.message;
					const label = (value) => value == null ? __("Unknown") : value ? __("Rescue") : __("Normal");
					const message = __(
						"Last boot: {0}. Next boot: {1}. Repairs modify the original disk. Take a snapshot before repair. This selection applies on the next cold boot; it does not restart the server now. Enabling can wake a sleeping server.",
						[label(state.is_in_rescue_mode), label(state.is_rescue_mode_enabled)],
					);
					if (state.is_rescue_mode_enabled == null) {
						frappe.msgprint(message);
						return;
					}
					const question = state.is_rescue_mode_enabled ? __("Disable rescue?") : __("Enable rescue?");
					frappe.confirm(message + "<br>" + question, async () => {
						const response = await frappe.call({
							method: "central.api.servers.set_rescue_mode",
							args: { ...args, enabled: !state.is_rescue_mode_enabled }, freeze: true,
						});
						if (response.exc) return;
						frappe.msgprint(__("Boot selection accepted. Use the existing Start or Restart action, then open Rescue mode again to check status."));
					});
				}, __("Server"));
			}

			frm.add_custom_button(
				__("Sync state"),
				async () => {
					const response = await frm.call({
						doc: frm.doc,
						method: "sync_state",
						freeze: true,
						freeze_message: __("Asking the region…"),
					});
					if (response.exc) return;
					frappe.show_alert(
						{ message: __("The region reports {0}", [response.message.status]), indicator: "blue" },
						5,
					);
					await frm.reload_doc();
				},
				__("Server"),
			);
		}

		if (frm.doc.status === "Terminated") {
			frm.add_custom_button(__("Remove routes"), () =>
				frappe.confirm(__("Remove every site and domain route of {0}?", [frm.doc.resource_id]), () =>
					frm.call({ doc: frm.doc, method: "remove_routes", freeze: true }).then((r) => {
						if (r.exc) return;
						frappe.show_alert({ message: __("Route removal queued"), indicator: "blue" }, 5);
					}),
				),
			);
			return;
		}

		frm.add_custom_button(
			__("Take snapshot"),
			() =>
				frappe
					.call({
						method: "central.api.snapshots.take_snapshot",
						args: { team: frm.doc.team, resource_id: frm.doc.resource_id },
						freeze: true,
					})
					.then((r) => {
						if (r.exc) return;
						frappe.show_alert({ message: __("Snapshot started"), indicator: "blue" }, 5);
					}),
			__("Server"),
		);
		if (frm.doc.__onload?.has_wireguard_gateway || frm.doc.has_wireguard_access) {
			frm.add_custom_button(
				frm.doc.has_wireguard_access ? __("Turn Off WireGuard Access") : __("Turn On WireGuard Access"),
				() =>
					frappe
						.call({
							method: "central.api.servers.set_server_wireguard_access",
							args: {
								team: frm.doc.team,
								resource_id: frm.doc.resource_id,
								enabled: frm.doc.has_wireguard_access ? 0 : 1,
							},
							freeze: true,
						})
						.then((r) => !r.exc && frm.reload_doc()),
				__("Server"),
			);
		}
		frm.add_custom_button(
			frm.doc.is_termination_protected ? __("Turn Off Termination Protection") : __("Turn On Termination Protection"),
			() =>
				frappe
					.call({
						method: "central.api.servers.set_termination_protection",
						args: {
							team: frm.doc.team,
							resource_id: frm.doc.resource_id,
							enabled: frm.doc.is_termination_protected ? 0 : 1,
						},
						freeze: true,
					})
					.then((r) => !r.exc && frm.reload_doc()),
			__("Server"),
		);
		add_in_app_billing_button(frm);
		if (frappe.user.has_role("System Manager") && frm.doc.atlas_vm_id) {
			frm.add_custom_button(__("Compute Settings"), () => open_compute_settings(frm), __("Server"));
			add_plan_cpu_burst_button(frm);
			add_mail_ports_button(frm);
		}
		frm.add_custom_button(__("Start"), () => run(__("Start"), "start_server", "green"), __("Server"));
		frm.add_custom_button(__("Stop"), () => run(__("Stop"), "stop_server", "orange"), __("Server"));
		if (frm.doc.status === "Running") {
			frm.add_custom_button(
				__("Restart"),
				() => run(__("Restart"), "restart_server", "orange"),
				__("Server"),
			);
		}
		frm.add_custom_button(
			__("Terminate"),
			() =>
				frappe.confirm(__("Terminate {0}?", [frm.doc.resource_id]), () =>
					run(__("Terminate"), "terminate_server", "red"),
				),
			__("Server"),
		);
	},
});

async function add_plan_cpu_burst_button(frm) {
	if (frm.doc.status !== "Running" || !frm.doc.plan) return;

	const { message } = await frappe.db.get_value("Plan", frm.doc.plan, "burst_vcpus");
	if (!message?.burst_vcpus) return;

	frm.add_custom_button(
		__("Apply Plan CPU Burst"),
		() =>
			frappe.confirm(
				__("Give {0} the CPU burst of plan {1}? The server stops and starts once.", [
					frm.doc.resource_id,
					frm.doc.plan,
				]),
				async () => {
					const result = await frm.call({ doc: frm.doc, method: "apply_plan_cpu_burst", freeze: true });
					if (result.exc) return;
					frappe.show_alert({ message: __("CPU burst queued. The server restarts once."), indicator: "blue" }, 5);
					frm.reload_doc();
				},
			),
		__("Server"),
	);
}

function add_mail_ports_button(frm) {
	const is_allowed = Boolean(frm.doc.are_mail_ports_allowed);
	const question = is_allowed
		? __("Block SMTP ports 25 and 2525 on {0}? Open mail connections stop at once.", [frm.doc.resource_id])
		: __("Allow SMTP ports 25 and 2525 on {0}? The server can then send and receive mail directly.", [
				frm.doc.resource_id,
			]);

	frm.add_custom_button(
		is_allowed ? __("Block Mail Ports") : __("Allow Mail Ports"),
		() =>
			frappe.confirm(question, async () => {
				const result = await frm.call({
					doc: frm.doc,
					method: "set_mail_ports",
					args: { is_allowed: is_allowed ? 0 : 1 },
					freeze: true,
				});
				if (!result.exc) frm.reload_doc();
			}),
		__("Server"),
	);
}

async function open_compute_settings(frm) {
	const response = await frm.call({ doc: frm.doc, method: "get_compute_settings", freeze: true });
	if (response.exc || !response.message) return;

	const { is_offload_allowed, ...settings } = response.message;
	const offload_description = is_offload_allowed
		? __("Only for servers with at most 4 GiB memory and 50 GiB disk.")
		: __("Only for servers with at most 4 GiB memory and 50 GiB disk. This server is larger.");
	const dialog = new frappe.ui.Dialog({
		title: __("Compute Settings"),
		fields: [
			{
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"The region keeps these settings. Zero turns a setting off. On an internal team, the server owner can also change Sleep After Idle on the server page. A resize keeps sleep, and turns deep sleep and coma off when the new size is too large.",
				)}</p>`,
			},
			{ fieldtype: "Section Break", label: __("Sleep") },
			{
				fieldname: "sleep_after_idle_seconds",
				fieldtype: "Int",
				label: __("Sleep After Idle (seconds)"),
				description: __("Save memory and stop the server after this idle time. The next request wakes it."),
			},
			{
				fieldname: "deep_sleep_after_idle_seconds",
				fieldtype: "Int",
				label: __("Deep Sleep After Idle (seconds)"),
				description: `${__("Move saved memory to object storage.")} ${offload_description}`,
				read_only: !is_offload_allowed,
			},
			{
				fieldname: "coma_after_idle_seconds",
				fieldtype: "Int",
				label: __("Coma After Idle (seconds)"),
				description: `${__("Also move the disk to object storage. Must be longer than deep sleep.")} ${offload_description}`,
				read_only: !is_offload_allowed,
			},
			{ fieldtype: "Section Break", label: __("CPU Burst") },
			{ fieldname: "is_burstable", fieldtype: "Check", label: __("Burstable") },
			{
				fieldname: "baseline_cpu_millicores",
				fieldtype: "Int",
				label: __("Baseline CPU (millicores)"),
				description: __("CPU the server can always use. Zero uses 20% of its CPU."),
				depends_on: "is_burstable",
			},
			{
				fieldname: "sliding_window_minutes",
				fieldtype: "Int",
				label: __("Sliding Window (minutes)"),
				description: __("How far back average CPU use is measured. Zero uses 60."),
				depends_on: "is_burstable",
			},
		],
		primary_action_label: __("Save"),
		async primary_action(values) {
			const result = await frm.call({
				doc: frm.doc,
				method: "set_compute_settings",
				args: { settings: { ...values, is_burstable: Boolean(values.is_burstable) } },
				freeze: true,
			});
			if (result.exc) return;
			dialog.hide();
			frappe.show_alert({ message: __("Compute settings saved"), indicator: "green" }, 5);
			frm.reload_doc();
		},
	});
	dialog.set_values({ ...settings, is_burstable: settings.is_burstable ? 1 : 0 });
	dialog.show();
}

// Off when someone else, such as a partner, pays for the server: in-app Cloud Settings then shows who manages billing.
function add_in_app_billing_button(frm) {
	const server = frappe.utils.escape_html(frm.doc.title || frm.doc.resource_id);
	if (frm.doc.allow_in_app_billing) frm.dashboard.clear_headline();
	else
		frm.dashboard.set_headline_alert(
			__("In-app cloud billing is off. Users on the sites of this server see that the team manages billing and cannot change it in the app."),
			"orange",
		);
	// The team's switch wins over this server's.
	frappe.db.get_value("Team", frm.doc.team, "allow_in_app_billing").then(({ message }) => {
		if (message && !message.allow_in_app_billing)
			frm.dashboard.set_headline_alert(
				__("In-app cloud billing is off for the whole team. Change it on the Team."),
				"orange",
			);
	});

	const set_in_app_billing = (enabled) =>
		frappe
			.call({
				method: "central.api.servers.set_in_app_billing",
				args: { team: frm.doc.team, resource_id: frm.doc.resource_id, enabled },
				freeze: true,
			})
			.then((r) => !r.exc && frm.reload_doc());

	if (frm.doc.allow_in_app_billing)
		frm.add_custom_button(
			__("Disable In-App Cloud Billing"),
			() =>
				frappe.confirm(
					__("Disable in-app cloud billing for {0}? Users on its sites will see that the team manages billing, and cannot change the plan, payment methods or billing details in the app.", [server]),
					() => set_in_app_billing(0),
				),
			__("Server"),
		);
	else
		frm.add_custom_button(
			__("Enable In-App Cloud Billing"),
			() =>
				frappe.confirm(
					__("Enable in-app cloud billing for {0}? Every System Manager on its sites can then change the plan, payment methods and billing details in the app.", [server]),
					() => set_in_app_billing(1),
				),
			__("Server"),
		);
}
