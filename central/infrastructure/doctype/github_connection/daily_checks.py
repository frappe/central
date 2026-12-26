import frappe
from frappe import _
from frappe.utils import add_days, date_diff, formatdate, getdate, now_datetime

from central.infrastructure.doctype.github_connection.github_connection import GitHubConnection
from central.integrations.github import GitHubAccess, GitHubApp, GitHubError, GitHubUnavailableError
from central.notification.engine import queue_event

DATE_FORMAT = "d MMM yyyy"
# A check is at most 2 calls. GitHub allows an installation 900 a minute and 5,000 an hour, and a customer's own
# token requests count too. The checks left over go first on the next day.
MAX_CHECKS_PER_INSTALLATION = 400


def run() -> None:
	"""Check who still has access to the granted repositories, and end the connections nobody made again."""
	queue_access_checks()
	start_reconnect_period()
	end_overdue_connections()
	send_reconnect_emails()


def start_reconnect_period() -> None:
	"""Give each active connection with no recorded GitHub user an end date. One that has a date keeps it."""
	frappe.db.set_value(
		"GitHub Connection",
		{
			"status": "Active",
			"github_user_id": ["is", "not set"],
			"reconnect_before": ["is", "not set"],
		},
		{
			"reconnect_before": add_days(getdate(), 14),
			"reconnect_reason": _("Frappe Cloud has no record of the person who connected GitHub."),
		},
		update_modified=False,
	)


def end_overdue_connections() -> None:
	for connection in lock_old_connections({"reconnect_before": ["<", getdate()]}):
		connection.disable(
			_(
				"Frappe Cloud had no record of the person who connected GitHub, so access ended after {0}."
			).format(formatdate(connection.reconnect_before, DATE_FORMAT))
		)


def send_reconnect_emails() -> None:
	"""Tell each team once when its connection gets an end date, and once more near that date."""
	# A removed server's credential is revoked, and no one can connect GitHub to it again.
	for connection in lock_old_connections(
		{"reconnect_before": ["is", "set"], "pilot_credential.status": "Active"}
	):
		emails_due = 2 if date_diff(connection.reconnect_before, getdate()) <= 3 else 1
		if connection.reconnect_emails_sent >= emails_due:
			continue

		connection.db_set("reconnect_emails_sent", emails_due, update_modified=False)
		queue_event(
			connection.team,
			"github_reconnect_needed",
			context={
				"account": connection.account,
				"reconnect_before": formatdate(connection.reconnect_before, DATE_FORMAT),
			},
			reference_doctype=connection.doctype,
			reference_name=connection.name,
		)


def lock_old_connections(filters: dict) -> list[GitHubConnection]:
	names = frappe.get_all("GitHub Connection", filters={"status": "Active", **filters}, pluck="name")
	connections = [frappe.get_doc("GitHub Connection", name, for_update=True) for name in names]
	# Someone can connect again between the two reads.
	return [row for row in connections if row.status == "Active" and row.reconnect_before]


def queue_access_checks() -> None:
	"""Queue one job for each GitHub installation, which several teams can share."""
	if not GitHubApp.is_configured():
		return

	for installation_id in {row.installation_id for row in get_granted_repositories()}:
		frappe.enqueue(
			check_installation,
			queue="long",
			installation_id=installation_id,
			job_id=f"github-access-check:{installation_id}",
			deduplicate=True,
		)


def check_installation(installation_id: str) -> None:
	"""Ask GitHub about the repositories granted through one installation, the ones checked longest ago first,
	and remove those that the person who connected can no longer write to."""
	rows = get_granted_repositories(installation_id, limit=MAX_CHECKS_PER_INSTALLATION)
	try:
		access = GitHubAccess(installation_id)
	except GitHubError:
		frappe.log_error(title=f"GitHub access check failed for installation {installation_id}")
		return

	answers = get_answers(access, rows)
	# GitHub took time to answer. A new transaction reads the grants as they are now.
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	for name in {row.connection for row in answers}:
		save_answers(access, name, [row for row in answers if row.connection == name])


def get_granted_repositories(installation_id: str | None = None, limit: int | None = None) -> list[dict]:
	"""The granted repositories of the connections with a recorded GitHub user, of one installation if given."""
	repository = frappe.qb.DocType("GitHub Connection Repository")
	connection = frappe.qb.DocType("GitHub Connection")
	installation = frappe.qb.DocType("GitHub Installation")
	credential = frappe.qb.DocType("Pilot Credential")
	query = (
		frappe.qb.from_(repository)
		.join(connection)
		.on((connection.name == repository.parent) & (repository.parenttype == "GitHub Connection"))
		.join(installation)
		.on(installation.name == connection.installation)
		.join(credential)
		.on(credential.name == connection.pilot_credential)
		.select(
			repository.name,
			repository.repository_id,
			repository.full_name,
			connection.name.as_("connection"),
			connection.version,
			connection.github_user_id,
			installation.installation_id,
		)
		.where(connection.status == "Active")
		.where(connection.github_user_id != "")
		.where(installation.status == "Active")
		.where(credential.status == "Active")
		.orderby(repository.access_checked_at)
	)
	if installation_id:
		query = query.where(installation.installation_id == installation_id)
	if limit:
		query = query.limit(limit)
	return query.run(as_dict=True)


def get_answers(access: GitHubAccess, rows: list[dict]) -> list[dict]:
	"""The rows GitHub gave a clear answer for, each with `has_access`. It stops when GitHub is unavailable."""
	known: dict[tuple[str, str], bool] = {}
	answers = []
	for row in rows:
		key = (row.github_user_id, row.repository_id)
		try:
			if key not in known:
				known[key] = access.has_write_access(row.github_user_id, row.full_name)
		except GitHubUnavailableError:
			frappe.log_error(title=f"GitHub access check stopped for installation {row.installation_id}")
			break
		except GitHubError:
			frappe.log_error(
				title=f"GitHub access check failed for {row.full_name}",
				reference_doctype="GitHub Connection",
				reference_name=row.connection,
			)
			continue
		answers.append(row.update(has_access=known[key]))

	return answers


def save_answers(access: GitHubAccess, name: str, answers: list[dict]) -> None:
	connection = GitHubConnection.lock_unchanged(name, answers[0].version)
	if not connection:
		return

	lost = {row.repository_id for row in answers if not row.has_access}
	if lost:
		connection.remove_lost_repositories(lost, access.get_login(connection.github_user_id))

	confirmed = [row.name for row in answers if row.has_access]
	if confirmed:
		frappe.db.set_value(
			"GitHub Connection Repository",
			{"name": ["in", confirmed]},
			"access_checked_at",
			now_datetime(),
			update_modified=False,
		)
