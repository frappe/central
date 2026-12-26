from central.infrastructure.doctype.github_connection.daily_checks import start_reconnect_period


def execute() -> None:
	"""Give connections with no recorded GitHub user 14 days from now. The daily job emails their teams, because
	a patch runs before the email's event type is imported."""
	start_reconnect_period()
