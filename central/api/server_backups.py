import frappe
from frappe.utils.translations import _lt

from central.api.models.servers import BackupDownload, BackupPage, DeleteBackupsResponse
from central.infrastructure.doctype.virtual_machine.virtual_machine import get_team_server
from central.integrations.object_storage import (
	ObjectStorageNotFound,
	validate_delete_targets,
	validate_object_key,
)
from central.utils.guards import require_capability

BACKUPS_DENIED = _lt("You can't open this server's backups. Ask a team admin to review your access.")


@frappe.whitelist(methods=["GET"])
@require_capability("server:snapshot", BACKUPS_DENIED, server="resource_id")
def list_backups(
	team: str | None = None,
	resource_id: str | None = None,
	prefix: str = "",
	offset: str | None = None,
	limit: int = 100,
) -> BackupPage:
	"""One page of a terminated server's backup files and folders under `prefix`. Pass
	`next_offset` back as `offset` for the next page. `has_bucket` is false for a server
	whose plan kept no offsite backups."""
	try:
		page = get_team_server(team, resource_id).get_backup_bucket().fetch_objects(prefix, offset, limit)
	except ObjectStorageNotFound:
		return BackupPage(objects=[], folders=[], next_offset=None, has_bucket=False)

	return BackupPage(**page, has_bucket=True)


# A download reads a site's data, which server:view does not grant.
@frappe.whitelist(methods=["GET"])
@require_capability("server:snapshot", BACKUPS_DENIED, server="resource_id")
def get_backup_url(
	team: str | None = None, resource_id: str | None = None, key: str | None = None
) -> BackupDownload:
	"""A short-lived download link for one backup file. Cargo Settings set how long it lasts."""
	validate_object_key(key)

	return BackupDownload(url=get_team_server(team, resource_id).get_backup_bucket().get_download_url(key))


@frappe.whitelist(methods=["POST"])
@require_capability("server:snapshot", BACKUPS_DENIED, server="resource_id")
def delete_backups(
	team: str | None = None,
	resource_id: str | None = None,
	keys: list[str] | None = None,
	prefixes: list[str] | None = None,
) -> DeleteBackupsResponse:
	"""Delete backup files and folders. A folder prefix ends in `/` and takes everything under
	it. Refuses more than 1000 objects in total."""
	keys, prefixes = keys or [], prefixes or []
	validate_delete_targets(keys, prefixes)

	deleted = get_team_server(team, resource_id).get_backup_bucket().delete_objects(keys, prefixes)
	return DeleteBackupsResponse(deleted=deleted)
