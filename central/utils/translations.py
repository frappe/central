from __future__ import annotations

import frappe
import frappe.translate


def get_translations_version() -> str:
	"""Return Frappe's translation version, or the asset build version when unavailable."""
	get_version = getattr(frappe.translate, "get_translation_version", None)
	if callable(get_version):
		return get_version()
	return frappe.utils.get_build_version()


def get_inline_translations() -> dict[str, str] | None:
	"""Return boot translations to inline when Frappe lacks `get_boot_translations`.

	Returns `None` when the framework endpoint exists so clients fetch and cache it normally.
	Returns `{}` for English so clients skip calling the missing endpoint.
	"""
	if callable(getattr(frappe.translate, "get_boot_translations", None)):
		return None

	lang = frappe.local.lang
	if not lang or lang == "en":
		return {}

	get_messages = getattr(frappe.translate, "get_messages_for_boot", None)
	if callable(get_messages):
		return get_messages()
	return frappe.translate.get_all_translations(lang)
