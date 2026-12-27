# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.user import is_website_user

from central.iam import OPERATOR_BYPASS_ROLE, SUPPORT_OPERATOR_ROLE


class CentralSettings(Document):
	"""Console feature flags, one Check each, read at page boot so the console can hide an area."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		affiliate_cookie_days: DF.Int
		articles_enabled: DF.Check
		block_disposable_emails: DF.Check
		blocked_email_domains: DF.SmallText | None
		blocked_mail_servers: DF.SmallText | None
		central_id: DF.Int
		common_site_config: DF.JSON | None
		crm_api_key: DF.Data | None
		crm_api_secret: DF.Password | None
		crm_lead_sync_enabled: DF.Check
		crm_lead_sync_products: DF.Literal["All Products", "ERPNext Only"]
		crm_url: DF.Data | None
		disk_iops: DF.Int
		disk_throughput_mibps: DF.Int
		enable_addons: DF.Check
		enable_affiliates: DF.Check
		enable_email_delivery_service: DF.Check
		enable_firewall: DF.Check
		enable_llm_service: DF.Check
		enable_object_storage_service: DF.Check
		enable_pdf_print_service: DF.Check
		enable_public_ipv4: DF.Check
		enable_public_ipv6: DF.Check
		enable_push_to_deploy: DF.Check
		feedback_url: DF.Data | None
		github_app_id: DF.Data | None
		github_app_slug: DF.Data | None
		github_client_id: DF.Data | None
		github_client_secret: DF.Password | None
		github_private_key: DF.Password | None
		github_webhook_secret: DF.Password | None
		helpdesk_api_key: DF.Data | None
		helpdesk_api_secret: DF.Password | None
		helpdesk_caller: DF.Link | None
		helpdesk_url: DF.Data | None
		included_transfer_gb: DF.Int
		invitation_expiry_days: DF.Int
		invitation_resend_cooldown_minutes: DF.Int
		invitations_per_hour: DF.Int
		pilot_token_lifetime_days: DF.Int
		press_signup_token: DF.Password | None
		privacy_version: DF.Data | None
		private_network_throughput_mibps: DF.Int
		public_network_throughput_mibps: DF.Int
		require_payment_method: DF.Check
		sign_in_code_attempts: DF.Int
		new_accounts_per_ip_per_hour: DF.Int
		sign_in_codes_per_email: DF.Int
		signup_image_minimum_age_minutes: DF.Int
		support_ticket_url: DF.Data | None
		pause_trial_backups: DF.Check
		terms_version: DF.Data | None
		trial_backup_retention_days: DF.Int
		trial_coma_after_idle_minutes: DF.Int
		trial_days: DF.Int
		trial_deep_sleep_after_idle_minutes: DF.Int
		trial_deleted_page_days: DF.Int
		trial_deletion_days: DF.Int
		trial_idle_shutdown_minutes: DF.Int
		trial_notice_days: DF.Int
		trial_servers_per_team: DF.Int
		updates_email_group: DF.Link | None
		wildcard_domain: DF.Data | None
	# end: auto-generated types

	def validate(self) -> None:
		self.validate_limits()
		self.validate_trial_sleep_times()
		self.validate_common_site_config()
		self.validate_helpdesk_caller()

	def on_update(self) -> None:
		from central.infrastructure.doctype.blocked_domain.blocked_domain import seed_regional_domains
		from central.infrastructure.doctype.github_installation.github_installation import GitHubInstallation

		if self.has_value_changed("wildcard_domain"):
			seed_regional_domains()
		if self.has_value_changed("github_app_id"):
			GitHubInstallation.disable_all()

	def validate_limits(self) -> None:
		"""A zero would refuse every invitation or sign-in code, or give a new server no disk or network."""
		for fieldname in (
			"invitations_per_hour",
			"sign_in_code_attempts",
			"sign_in_codes_per_email",
			"disk_iops",
			"disk_throughput_mibps",
			"private_network_throughput_mibps",
			"public_network_throughput_mibps",
		):
			if self.get(fieldname) < 1:
				frappe.throw(_("{0} must be at least 1.").format(_(self.meta.get_label(fieldname))))

	def validate_helpdesk_caller(self) -> None:
		"""Frappe refuses a Website User on the Helpdesk endpoints, so the caller needs a role with
		desk access or a custom User Type."""
		if self.helpdesk_caller and is_website_user(self.helpdesk_caller):
			frappe.throw(
				_("Give the Helpdesk Caller a role with desk access or a custom User Type."),
				frappe.ValidationError,
			)

	def validate_trial_sleep_times(self) -> None:
		"""Each offload starts from the last request, so a shorter delay than the step before it
		would offload a server the moment it sleeps. Atlas also refuses coma without a shorter deep sleep."""
		deep_sleep, coma = self.trial_deep_sleep_after_idle_minutes, self.trial_coma_after_idle_minutes
		if deep_sleep and not 0 < self.trial_idle_shutdown_minutes < deep_sleep:
			frappe.throw(_("Trial Deep Sleep After Idle must be longer than Trial Idle Shutdown."))
		if coma and not 0 < deep_sleep < coma:
			frappe.throw(_("Trial Coma After Idle must be longer than Trial Deep Sleep After Idle."))

	def get_trial_sleep_offload(self, memory_mib: int, disk_mib: int) -> dict[str, int]:
		"""The deep sleep and coma delays of a new trial server, in seconds. Empty when they are
		off or the server is larger than Atlas allows for them."""
		from central.integrations.servers import is_offload_allowed

		if not self.trial_deep_sleep_after_idle_minutes or not is_offload_allowed(memory_mib, disk_mib):
			return {}

		return {
			"deep_sleep_after_idle_seconds": self.trial_deep_sleep_after_idle_minutes * 60,
			"coma_after_idle_seconds": self.trial_coma_after_idle_minutes * 60,
		}

	def validate_common_site_config(self) -> None:
		from central.integrations.atlas import MAXIMUM_METADATA_BYTES

		try:
			config = self.get_common_site_config()
		except ValueError:
			config = None
		if not isinstance(config, dict):
			frappe.throw(_('Common Site Config must be a JSON object, such as {"key": "value"}.'))
		if len(json.dumps(config).encode()) > MAXIMUM_METADATA_BYTES:
			frappe.throw(_("Common Site Config must fit in {0} bytes.").format(MAXIMUM_METADATA_BYTES))

	def get_common_site_config(self) -> dict:
		return frappe.parse_json(self.common_site_config or "{}")

	def feature_flags(self) -> dict[str, bool]:
		"""The console's feature flags as a plain {name: bool} map for window boot.
		`addons` gates the whole area; the rest are per-service rollout switches the
		Add-ons page reads to decide which cards are live vs "coming soon"."""
		return {
			"addons": bool(self.enable_addons),
			"llm": bool(self.enable_llm_service),
			"pdf": bool(self.enable_pdf_print_service),
			"email": bool(self.enable_email_delivery_service),
			"storage": bool(self.enable_object_storage_service),
			"public_ipv4": bool(self.enable_public_ipv4),
			"public_ipv6": bool(self.enable_public_ipv6),
			"firewall": bool(self.enable_firewall),
			"affiliates": bool(self.enable_affiliates),
		}

	def require_affiliates(self) -> None:
		"""Refuse an affiliate program request while Enable Affiliates is off."""
		if not self.enable_affiliates:
			frappe.throw(_("The affiliate program is not available."), frappe.PermissionError)

	def require_helpdesk_caller(self, user: str, allow_support_staff: bool = True) -> None:
		"""Refuse a Helpdesk endpoint call from anyone but Helpdesk or support staff.
		1. The Helpdesk Caller user passes.
		2. A System Manager or a Support Operator passes, unless `allow_support_staff` is False.
		3. Everyone else is refused, so an empty Helpdesk Caller lets only rule 2 pass."""
		if self.helpdesk_caller and user == self.helpdesk_caller:
			return
		if allow_support_staff and {OPERATOR_BYPASS_ROLE, SUPPORT_OPERATOR_ROLE} & set(
			frappe.get_roles(user)
		):
			return
		frappe.throw(_("Only Helpdesk can call this method."), frappe.PermissionError)

	def help_links(self) -> dict[str, str | bool | None]:
		"""The console's Help menu links for window boot. An empty URL hides its menu item.
		`in_app_tickets` is true once the Helpdesk URL, key and secret are all set.
		`articles_enabled` makes the ticket dialog search help articles before it offers a ticket."""
		return {
			"support_ticket_url": self.support_ticket_url or None,
			"feedback_url": self.feedback_url or None,
			"articles_enabled": bool(self.articles_enabled),
			"in_app_tickets": bool(
				self.helpdesk_url
				and self.helpdesk_api_key
				and self.get_password("helpdesk_api_secret", raise_exception=False)
			),
		}

	def require_new_server_network_options(
		self, has_public_ipv4: bool, has_public_ipv6: bool, is_firewall_enabled: bool
	) -> None:
		"""Refuse a network option that the New server page does not offer yet."""
		refusals = (
			(has_public_ipv4 and not self.enable_public_ipv4, _("A public IPv4 address")),
			(has_public_ipv6 and not self.enable_public_ipv6, _("A public IPv6 address")),
			(is_firewall_enabled and not self.enable_firewall, _("The firewall")),
		)
		for is_refused, option in refusals:
			if is_refused:
				frappe.throw(_("{0} is not available for new servers yet.").format(option))
