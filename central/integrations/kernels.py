from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe import _

from central.central.doctype.activity_event.activity_event import ActivityEvent, get_detail
from central.central.doctype.activity_event.tracked import KERNEL_CHANGED
from central.errors import AtlasConnectionError, AtlasRequestUncertain, throw_action_error
from central.integrations.servers import get_client, get_remote_server

if TYPE_CHECKING:
	from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine


def get_kernel_state(server: VirtualMachine) -> dict:
	"""Read the kernel the server boots and every kernel its region offers for its architecture."""
	remote = get_remote_server(server)
	architecture, kernel_id = remote.get("architecture"), remote.get("kernel_id")
	if not isinstance(architecture, str) or not architecture:
		raise AtlasConnectionError(_("Atlas returned an invalid server architecture."))
	if kernel_id is not None and not isinstance(kernel_id, str):
		raise AtlasConnectionError(_("Atlas returned an invalid kernel."))

	kernels = [_read_kernel(kernel) for kernel in get_client(server).list_kernels(architecture)]
	return {"kernel_id": kernel_id, "kernels": kernels}


def change_kernel(server: VirtualMachine, kernel_id: str) -> None:
	"""Boot another kernel of the server's architecture. The region restarts the server at once."""
	state = get_kernel_state(server)
	titles = {kernel["id"]: kernel["title"] for kernel in state["kernels"]}
	if kernel_id not in titles:
		frappe.throw(_("This kernel isn't available for this server. Refresh the page and pick another."))
	if kernel_id == state["kernel_id"]:
		frappe.throw(_("The server already boots this kernel."))

	try:
		get_client(server).change_kernel(server.atlas_vm_id, kernel_id)
	except AtlasRequestUncertain:
		throw_action_error(
			"OUTCOME_UNKNOWN",
			remediation=_("Refresh the page to check the kernel before you try again."),
		)

	detail = get_detail("Kernel", titles.get(state["kernel_id"]), titles[kernel_id])
	ActivityEvent.record(server, "server.kernel_changed", KERNEL_CHANGED, details=[detail])


def _read_kernel(kernel: dict) -> dict[str, str]:
	"""Keep the ID and a display title. A kernel without a title shows the start of its digest."""
	if not isinstance(kernel, dict) or not isinstance(kernel.get("id"), str) or not kernel["id"]:
		raise AtlasConnectionError(_("Atlas returned an invalid kernel."))

	title = kernel.get("title")
	if title is not None and not isinstance(title, str):
		raise AtlasConnectionError(_("Atlas returned an invalid kernel."))

	return {"id": kernel["id"], "title": title or kernel["id"][:12]}
