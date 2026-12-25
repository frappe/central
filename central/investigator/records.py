from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.flow import ToolContext, tool
from frappe.flow.tools import builtins

from central.investigator.scope import (
	approves_itself,
	get_session_server,
	is_outside_scope,
	records_need_confirmation,
	reports_need_confirmation,
)


def _confirm_records(arguments: dict) -> str:
	return _("Read {0} of {1} records with filters {2}? They can belong to another team.").format(
		arguments.get("fields") or ["name"], arguments.get("doctype"), arguments.get("filters") or {}
	)


def _confirm_report(arguments: dict) -> str:
	return _("Run the report {0} with filters {1}? It can show the data of other teams.").format(
		arguments.get("report_name"), arguments.get("filters") or {}
	)


@tool(
	description=builtins.read_records.description
	+ "\n\nAfter the first Pilot call, filter by the `server` or the `team` of the session. Any other read asks the user.",
	requires_confirmation=lambda arguments: records_need_confirmation(
		arguments.get("doctype"), arguments.get("filters")
	),
	confirm_prompt=_confirm_records,
	needs_user=True,
)
def read_records(
	doctype: str,
	filters: dict | None = None,
	fields: list[str] | None = None,
	limit: int = 20,
	order_by: str | None = None,
	parent_doctype: str | None = None,
	*,
	ctx: ToolContext,
) -> dict[str, Any]:
	if approves_itself(ctx) and is_outside_scope(ctx.session_id, doctype, filters):
		_refuse_unattended_read()
	return builtins.read_records(
		doctype=doctype,
		filters=filters,
		fields=fields,
		limit=limit,
		order_by=order_by,
		parent_doctype=parent_doctype,
		ctx=ctx,
	)


@tool(
	description=builtins.run_report.description
	+ "\n\nAfter the first Pilot call, each report asks the user.",
	requires_confirmation=lambda arguments: reports_need_confirmation(),
	confirm_prompt=_confirm_report,
	needs_user=True,
	background=builtins.run_report.background,
)
def run_report(
	report_name: str, filters: dict | None = None, limit: int = 20, *, ctx: ToolContext
) -> dict[str, Any]:
	if approves_itself(ctx) and get_session_server(ctx.session_id):
		_refuse_unattended_read()
	return builtins.run_report(report_name=report_name, filters=filters, limit=limit, ctx=ctx)


def _refuse_unattended_read() -> None:
	frappe.throw(
		_(
			"Nobody approves the calls of this session, so it reads only the records of its own server and team."
		),
		frappe.PermissionError,
	)
