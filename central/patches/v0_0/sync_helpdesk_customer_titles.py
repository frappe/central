import frappe

from central.support import enqueue_helpdesk_customer_sync


def execute():
	"""Queue one sync per team, so every existing Helpdesk customer gets the team name as its title."""
	for team in frappe.get_all("Team", pluck="name"):
		enqueue_helpdesk_customer_sync(team)
