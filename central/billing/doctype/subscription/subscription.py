# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from central.billing.states import record_event
from central.iam import get_partner_team_of


class Subscription(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from central.billing.doctype.plan_includes.plan_includes import PlanIncludes

		account_standing: DF.Literal["Current", "Past Due", "Suspended"]
		server_id: DF.Link | None
		billing_cycle: DF.Literal["Monthly", "Annual"]
		cluster: DF.ReadOnly | None
		default_payment_method: DF.Link | None
		enabled: DF.Check
		gateway: DF.Link | None
		includes: DF.Table[PlanIncludes]
		partner_team: DF.Link | None
		plan: DF.Link | None
		pricing_mode: DF.Literal["Preset", "Composed"]
		service_subject: DF.Data | None
		vm_snapshot: DF.Link | None
		public_ip_server: DF.Link | None
		start_date: DF.Date | None
		stopped_for_nonpayment: DF.Check
		sub_category: DF.Link | None
		team: DF.Link
	# end: auto-generated types

	def before_insert(self):
		# A partner's spending limit on a customer counts what partner staff created. A queued
		# creation runs as Administrator, so `changed_by` names the person who asked for it.
		self.partner_team = get_partner_team_of(self.flags.changed_by or frappe.session.user, self.team)

	def validate(self):
		self.validate_duplicate_subscription()
		self.validate_duplicate_service_subject()
		self.validate_project()
		self.set_partner_team_on_change()

	def set_partner_team_on_change(self):
		"""A server that partner staff resize or resume counts toward the partner's spending limit,
		as one they created. Otherwise a partner could grow the customer's servers past its budget."""
		if self.is_new() or self.partner_team:
			return
		is_resumed = self.enabled and self.has_value_changed("enabled")
		if is_resumed or self._billing_segment_changed():
			self.partner_team = get_partner_team_of(self.flags.changed_by or frappe.session.user, self.team)

	def validate_project(self):
		"""A subscription may only be tagged into one of its own team's active projects.

		Generation already filters projects by team, so a foreign project would not
		misbill anyone — the tag would just be ignored and the server would land
		untagged on the consolidated invoice. Both checks are here to refuse a tag
		that would silently mean nothing, rather than let someone believe a server
		is tracked under a project when it is not. A disabled project is refused for
		the same reason: disabled means "no longer tracking", so its servers go
		untagged on the consolidated invoice.
		"""
		if not self.project:
			return

		project = frappe.db.get_value(
			"Project", self.project, ["team", "enabled", "spending_limit"], as_dict=True
		)
		if not project:
			return  # a broken link — Frappe's own link validation reports it better

		if project.team != self.team:
			frappe.throw(
				_("Project {0} belongs to team {1}, not {2}.").format(self.project, project.team, self.team)
			)
		if not project.enabled:
			frappe.throw(
				_("Project {0} is disabled; its servers bill untagged on {1}'s consolidated invoice.").format(
					self.project, self.team
				)
			)

		if self.is_new() or self.has_value_changed("project"):
			from central.billing.catalog.subscriptions import enforce_project_headroom

			rate, _currency = self.resolve_rate_snapshot()
			enforce_project_headroom(
				self.team, self.project, rate or 0, exclude=None if self.is_new() else self.name
			)

	def validate_duplicate_subscription(self):
		"""Block a second enabled subscription for the same team + server.

		A team can hold at most one active subscription per server; re-subscribing
		the same server must go through `change_plan`/`cancel_subscription`, not a
		second Subscription doc.
		"""
		if not (self.enabled and self.team and self.server_id):
			return

		duplicate = frappe.db.exists(
			"Subscription",
			{
				"name": ["!=", self.name],
				"team": self.team,
				"server_id": self.server_id,
				"enabled": 1,
			},
		)
		if duplicate:
			frappe.throw(
				_("Team {0} already has an active subscription ({1}) for server {2}.").format(
					self.team, duplicate, self.server_id
				),
				frappe.DuplicateEntryError,
			)

	def validate_duplicate_service_subject(self):
		"""One active subscription per synthesized service subject (ADR 0013/0015).

		The subject already encodes (team, service-plan, cluster), so this makes
		provisioning idempotent: a second subscribe of the same service on the same
		cluster must reuse the existing subject, not open a parallel one."""
		if not (self.enabled and self.service_subject):
			return

		duplicate = frappe.db.exists(
			"Subscription",
			{
				"name": ["!=", self.name],
				"service_subject": self.service_subject,
				"enabled": 1,
			},
		)
		if duplicate:
			frappe.throw(
				_("Service subject {0} already has an active subscription ({1}).").format(
					self.service_subject, duplicate
				),
				frappe.DuplicateEntryError,
			)

	def after_insert(self):
		"""Log a 'Created' Subscription Change, with a rate snapshot, on insert.

		The segment opens when the subscription starts (see `_opening_time`)."""
		rate, currency = self.flags.opening_quote or self.resolve_rate_snapshot()
		effective_at = self._opening_time()
		frappe.get_doc(
			{
				"doctype": "Subscription Change",
				"subscription": self.name,
				"change_type": "Created",
				"new_value": self.segment_label(),
				"locked_rate": rate,
				"currency": currency,
				"effective_at": effective_at,
				"changed_by": frappe.session.user,
			}
		).insert(ignore_permissions=True)
		record_event(self, "Subscription Created", reason=self.plan)

	def _opening_time(self):
		"""Now for a subscription that starts today, so a server that runs a few hours bills
		those hours and not the hours since midnight. A backdated start opens at its date."""
		now = frappe.utils.now_datetime()
		if not self.start_date or frappe.utils.getdate(self.start_date) == now.date():
			return now
		return frappe.utils.get_datetime(self.start_date)

	def on_update(self):
		# on_update fires during the initial insert too; after_insert already logs the
		# 'Created' segment, so only open a new segment on a genuine later edit that
		# changes what is billed (the preset plan, the mode, the profile, or the
		# composition) — a payment-method or standing edit is not a price event.
		if not self.flags.in_insert and self._billing_segment_changed():
			self.log_plan_change()
		self.sync_customer_once_active()
		self.record_change_event()

	def record_change_event(self):
		"""Keep subscription changes in the billing activity."""
		if not self.get_doc_before_save():
			return
		if self.has_value_changed("enabled"):
			record_event(
				self, "Subscription Enabled" if self.enabled else "Subscription Disabled", reason=self.plan
			)
		elif self.has_value_changed("plan"):
			record_event(self, "Subscription Plan Changed", reason=self.plan)

	def sync_customer_once_active(self):
		"""An enabled subscription is what makes a team a customer in the accounting system."""
		if not self.enabled or not self.has_value_changed("enabled"):
			return
		from central.billing.ingester.customer import enqueue_for

		enqueue_for(self.team)

	def _billing_segment_changed(self) -> bool:
		"""Whether this save opens a new billing segment (a re-lock, #82)."""
		if any(self.has_value_changed(f) for f in ("plan", "pricing_mode", "sub_category")):
			return True
		before = self.get_doc_before_save()
		if not before:
			return False
		from central.billing.catalog.composition import composition_quantities

		return composition_quantities(before.includes or []) != composition_quantities(self.includes or [])

	def log_plan_change(self):
		"""Log a 'Plan Changed' Subscription Change, with a fresh rate snapshot — the
		`changed`-event re-lock: it closes the open segment and opens a new one at
		today's rate (ADR 0010). Used by both a preset plan change and a composed
		resize / mode switch (#82)."""
		previous = self.get_doc_before_save()
		# A resize that keeps a preset's bundle price and only adds for extra disk passes the
		# rate explicitly, since it is not the à-la-carte composition total.
		rate, currency = self.flags.locked_rate_override or self.resolve_rate_snapshot()
		frappe.get_doc(
			{
				"doctype": "Subscription Change",
				"subscription": self.name,
				"change_type": "Plan Changed",
				"old_value": self._segment_label(previous) if previous else None,
				"new_value": self.segment_label(),
				"locked_rate": rate,
				"currency": currency,
				"effective_at": frappe.utils.now_datetime(),
				"changed_by": self.flags.changed_by or frappe.session.user,
			}
		).insert(ignore_permissions=True)

	def segment_label(self) -> str | None:
		"""What this subscription's current billed segment shows (see `_segment_label`)."""
		return self._segment_label(self)

	@staticmethod
	def _segment_label(doc) -> str | None:
		"""A segment's description: the Plan for a preset, the composition for a
		composed config (e.g. 'Custom: 2 vCPU · 4 GB RAM · 40 GB disk'). Stored on the
		change row's `new_value`, which the invoice line surfaces as its description."""
		if doc.get("vm_snapshot"):
			size = sum(row.quantity for row in doc.includes)
			return f"Snapshot storage: {size:g} GB"
		if doc.get("public_ip_server"):
			title = frappe.db.get_value("Virtual Machine", doc.public_ip_server, "title")
			return f"Public IPv4: {title or doc.public_ip_server}"
		if doc.pricing_mode == "Composed":
			from central.billing.catalog.composition import config_summary

			summary = config_summary(doc.includes)
			return f"Custom: {summary}" if summary else "Custom config"
		return doc.plan

	def resolve_rate_snapshot(self, on_date=None) -> tuple[float | None, str | None]:
		"""The rate + currency to snapshot onto a Subscription Change now.

		Billing reads this snapshot forever for the segment it opens — never the
		live catalog rate — so re-resolving it later must not change past charges. A
		preset snapshots its Plan's flat rate; a composed config snapshots the
		whole-config rate `Σ(qty × component_rate)`, frozen as one number (ADR 0010).
		"""
		from central.billing.doctype.billing_profile.billing_profile import get_billing_currency

		# A partner that pays for the team prices its usage in the partner's currency.
		currency = get_billing_currency(self.team, on_date)
		if not currency:
			return None, None
		# A VM subscription resolves its cluster off the VirtualMachine; a team-level service
		# subject (no VirtualMachine) carries its cluster on the Subscription itself (ADR 0013).
		cluster = (
			frappe.db.get_value("Virtual Machine", self.server_id, "region") if self.server_id else None
		) or self.cluster

		if self.pricing_mode == "Composed":
			from central.billing.catalog.pricing import resolve_config_rate

			return resolve_config_rate(self.includes, currency, cluster), currency

		if not self.plan:
			return None, None
		rate = frappe.get_doc("Plan", self.plan).get_rate(currency, cluster)
		return rate, currency

	def enable(self):
		"""Mark this subscription enabled and save."""
		self.enabled = 1
		self.save(ignore_permissions=True)

	def disable(self):
		"""Mark this subscription disabled and save."""
		self.enabled = 0
		self.save(ignore_permissions=True)


def create_subscription(server_id: str):
	"""Create an enabled Subscription for a Virtual Machine, using its team + plan."""
	server = frappe.get_doc("Virtual Machine", server_id)
	return frappe.get_doc(
		{
			"doctype": "Subscription",
			"team": server.team,
			"server_id": server.name,
			"plan": server.plan,
			"enabled": 1,
		}
	).insert(ignore_permissions=True)


def on_doctype_update() -> None:
	# Run rate, the billing run and the inventory reports look subscriptions up by server and state.
	frappe.db.add_index("Subscription", ["server_id"])
	frappe.db.add_index("Subscription", ["enabled", "account_standing"])
	# Every server state report looks up the public IP and snapshot subscriptions of its server,
	# and a metered report the subscription of its subject.
	frappe.db.add_index("Subscription", ["public_ip_server"])
	frappe.db.add_index("Subscription", ["vm_snapshot"])
	frappe.db.add_index("Subscription", ["service_subject"])
