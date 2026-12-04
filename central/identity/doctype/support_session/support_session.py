from __future__ import annotations

from datetime import timedelta

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime, now_datetime

from central.iam import SUPPORT_OPERATOR_ROLE, clear_grants_cache, user_has_operator_bypass

SESSION_LENGTH = timedelta(hours=2)


class SupportSession(Document):
	"""A time-limited, read-only view of one team in the console for a Support Operator.
	`iam.resolve_user_grants` reads open sessions. Only `start` and `end` write them."""

	@staticmethod
	def start(team: str, reason: str, notify_owner: bool) -> SupportSession:
		"""Open a session for the session user on `team`, after it ends their open one there."""
		frappe.only_for(SUPPORT_OPERATOR_ROLE)
		operator = frappe.session.user
		SupportSession.end_open_sessions(operator, team)

		started_at = now_datetime()
		session = frappe.get_doc(
			{
				"doctype": "Support Session",
				"team": team,
				"operator": operator,
				"reason": reason,
				"notify_owner": int(notify_owner),
				"started_at": started_at,
				"expires_at": started_at + SESSION_LENGTH,
			}
		)
		# No role can create a session in Desk, so only this audited action opens one.
		session.insert(ignore_permissions=True)
		clear_grants_cache()

		return session

	@staticmethod
	def end_open_sessions(operator: str, team: str) -> None:
		"""End every open session of `operator` on `team`."""
		frappe.db.set_value(
			"Support Session",
			{
				"operator": operator,
				"team": team,
				"ended_at": ("is", "not set"),
				"expires_at": (">", now_datetime()),
			},
			"ended_at",
			now_datetime(),
		)
		clear_grants_cache()

	@property
	def is_open(self) -> bool:
		return not self.ended_at and get_datetime(self.expires_at) > now_datetime()

	@frappe.whitelist(methods=["POST"])
	def end(self) -> None:
		"""Desk action: end this session now. Only its operator or a System Manager may."""
		# Desk posts the whole document, so check the stored record, never the posted fields.
		self.reload()
		if self.operator != frappe.session.user and not user_has_operator_bypass():
			frappe.throw(_("Only the operator of this session can end it."), frappe.PermissionError)
		if not self.is_open:
			frappe.throw(_("This session has already ended."))

		self.db_set("ended_at", now_datetime())
		clear_grants_cache()


def on_doctype_update() -> None:
	frappe.db.add_index("Support Session", ["operator", "team"])
	frappe.db.add_index("Support Session", ["team"])
