# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_to_date, get_url, now_datetime

from central.integrations.oauth.adapters import get_adapter

WEBHOOK_PATH = "/api/method/central.api.webhooks.receive"
# Providers that let two keys work side by side allow at most 7 days
PREVIOUS_SECRET_DAYS = 7


class OAuthProvider(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.integrations.doctype.oauth_scope.oauth_scope import OAuthScope
		from frappe.integrations.doctype.query_parameters.query_parameters import QueryParameters
		from frappe.types import DF

		authorize_url: DF.Data
		client_id: DF.Data | None
		client_secret: DF.Password | None
		enabled: DF.Check
		previous_webhook_secret: DF.Password | None
		provider: DF.Data
		query_parameters: DF.Table[QueryParameters]
		scopes: DF.Table[OAuthScope]
		token_url: DF.Data
		webhook_secret: DF.Password | None
		webhook_secret_rotated_at: DF.Datetime | None
	# end: auto-generated types

	def validate(self):
		for field in ("authorize_url", "token_url"):
			if not self.get(field).startswith("https://"):
				frappe.throw(
					_("{0} must start with https://").format(_(self.meta.get_label(field))),
					title=_("Invalid URL"),
				)
		if self.enabled and not (
			self.client_id and self.get_password("client_secret", raise_exception=False)
		):
			frappe.throw(
				_("Add the Client ID and Client Secret before enabling {0}").format(self.provider),
				title=_("Missing credentials"),
			)
		self.keep_previous_webhook_secret()

	def keep_previous_webhook_secret(self) -> None:
		"""Keep the replaced secret for a while, so webhooks already signed with it still pass."""
		if self.is_new() or not self.webhook_secret or self.is_dummy_password(self.webhook_secret):
			return
		replaced = self.get_doc_before_save().get_password("webhook_secret", raise_exception=False)
		if replaced and replaced != self.webhook_secret:
			self.previous_webhook_secret = replaced
			self.webhook_secret_rotated_at = now_datetime()

	@property
	def webhook_url(self) -> str | None:
		"""Where the provider sends its webhooks, for a provider that has them."""
		if not get_adapter(self.provider).site_webhook_path:
			return None
		return f"{get_url(WEBHOOK_PATH)}?provider={self.provider}"

	def get_webhook_secrets(self) -> list[str]:
		"""The current secret, then the replaced one while it is still accepted."""
		secrets = [self.get_password("webhook_secret", raise_exception=False)]
		if self.webhook_secret_rotated_at and self.webhook_secret_rotated_at > add_to_date(
			now_datetime(), days=-PREVIOUS_SECRET_DAYS
		):
			secrets.append(self.get_password("previous_webhook_secret", raise_exception=False))
		return [secret for secret in secrets if secret]

	def get_scopes(self) -> list[str]:
		return [row.scope for row in self.scopes]

	def get_query_params(self) -> dict[str, str]:
		return {row.key: row.value for row in self.query_parameters}
