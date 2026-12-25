from __future__ import annotations

import json
import re
from collections.abc import Callable

import frappe
from frappe import _

from central.errors import AtlasConnectionError
from central.infrastructure.doctype.pilot_credential.pilot_credential import TOKEN_LENGTH, PilotCredential
from central.integrations.servers import get_client, get_remote_server

# The guest metadata key from which Pilot reads its Central credential on every call.
CREDENTIAL_KEY = "pilot-central"
TOKEN_PATTERN = re.compile(rf"[0-9a-f]{{{TOKEN_LENGTH}}}")
# What a hidden or shortened secret looks like in an answer.
HIDDEN_VALUE_PATTERN = re.compile(r"\*{3,}|•{3,}|\[(redacted|masked|hidden|truncated)", re.IGNORECASE)


def push_replacements(credentials: list[str]) -> None:
	"""Give the server of each credential its new token. Safe to repeat."""
	run_for_each(credentials, push_replacement)


def end_old_tokens(credentials: list[str]) -> None:
	"""End the old token of each stopped server that holds its new one. Safe to repeat."""
	run_for_each(credentials, end_old_token)


def run_for_each(credentials: list[str], action: Callable[[PilotCredential], None]) -> None:
	for name in credentials:
		credential = frappe.get_doc("Pilot Credential", name)
		try:
			action(credential)
		except frappe.ValidationError as error:
			credential.record_replacement_error(hide_tokens(str(error)))
		# A traceback in the log would show the metadata, so only the error type is kept.
		except Exception as error:
			credential.record_replacement_error(
				_("Central could not replace the token ({0}). Try again.").format(type(error).__name__)
			)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each result if the batch stops


def push_replacement(credential: PilotCredential) -> None:
	"""Change only the token in the server's metadata. Atlas stores the map of a stopped or
	sleeping server and does not wake it, so such a server reads the new token when it starts."""
	# Another run finished this request, and the server already uses its new token.
	if credential.replacement_status not in ("Requested", "Waiting for Server"):
		return

	server = frappe.get_doc("Virtual Machine", credential.server)
	metadata = read_metadata(get_remote_server(server))
	server_token = read_token(metadata)

	token = credential.get_replacement_token(server_token)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- accept the token before the server gets it

	if token != server_token:
		metadata[CREDENTIAL_KEY] = metadata[CREDENTIAL_KEY].replace(server_token, token)
		get_client(server).replace_vm_metadata(server.atlas_vm_id, metadata)
		if read_metadata(get_remote_server(server)) != metadata:
			raise AtlasConnectionError(_("Atlas did not confirm the new token on the server. Try again."))

	credential.record_replacement_placed(token)


def end_old_token(credential: PilotCredential) -> None:
	"""Atlas must report the server as stopped now, with the new token in its metadata. A server
	reads its metadata again at each start and each wake, so it then finds the new token."""
	remote = get_remote_server(frappe.get_doc("Virtual Machine", credential.server))
	if remote.get("current_state") == "stopped":
		credential.end_old_token(read_token(read_metadata(remote)))


def read_metadata(remote: dict) -> dict[str, str]:
	"""The server's whole metadata map. The write replaces the map, so a map with a hidden or
	shortened value is refused here."""
	metadata = (remote.get("guest") or {}).get("metadata")
	if not isinstance(metadata, dict) or not metadata.get(CREDENTIAL_KEY):
		raise AtlasConnectionError(_("Atlas did not return the credential in the server metadata."))

	for key, value in metadata.items():
		if not is_complete_value(key, value):
			raise AtlasConnectionError(_("Atlas returned an incomplete value for {0}.").format(key))

	return metadata


def is_complete_value(key: str, value: object) -> bool:
	if not isinstance(value, str) or not value or HIDDEN_VALUE_PATTERN.search(value):
		return False
	if not key.startswith("pilot-"):
		return True

	# Central writes each Pilot value as a JSON object, and a shortened one does not parse.
	try:
		return isinstance(json.loads(value), dict)
	except ValueError:
		return False


def read_token(metadata: dict[str, str]) -> str:
	token = json.loads(metadata[CREDENTIAL_KEY]).get("central_auth_token")
	if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
		raise AtlasConnectionError(_("Atlas returned an incomplete credential in the server metadata."))

	return token


def hide_tokens(message: str) -> str:
	return TOKEN_PATTERN.sub(_("[hidden]"), message)
