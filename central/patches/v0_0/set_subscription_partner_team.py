import frappe

from central.iam import get_partner_team_of


def execute() -> None:
	"""Record the partner team on each server that partner staff created before servers recorded
	it, so a customer's budget for its partner counts them. The creator is the subscription owner."""
	subscription = frappe.qb.DocType("Subscription")
	link = frappe.qb.DocType("Partner Link")
	rows = (
		frappe.qb.from_(subscription)
		.join(link)
		.on(link.customer_team == subscription.team)
		.select(subscription.name, subscription.team, subscription.owner)
		.where(
			(link.status == "Active")
			& (subscription.partner_team.isnull() | (subscription.partner_team == ""))
		)
	).run(as_dict=True)

	for row in rows:
		if partner_team := get_partner_team_of(row.owner, row.team):
			frappe.db.set_value("Subscription", row.name, "partner_team", partner_team, update_modified=False)
