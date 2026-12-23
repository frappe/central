import html

import frappe

from central.billing.payments.profile import suggested_legal_name


def execute() -> None:
	"""The billing form used to start a blank legal name from the team name, such as "Asha's Team",
	and customers saved it unchanged. Such a profile gets its owner's name. A team that has an invoice
	keeps its legal name, because the issued invoice carries it."""
	for row in _uninvoiced_profiles_named_like_a_team():
		if not _is_owner_team_name(row):
			continue

		doc = frappe.get_doc("Billing Profile", row.team)
		doc.legal_name = suggested_legal_name(row.team)
		try:
			# Saved, not set, so the customer sync and the Stripe customers get the new name.
			doc.save()
		except frappe.ValidationError:
			frappe.log_error(
				title=f"Legal name not set for {row.team}",
				reference_doctype="Billing Profile",
				reference_name=row.team,
			)


def _uninvoiced_profiles_named_like_a_team() -> list[frappe._dict]:
	profile = frappe.qb.DocType("Billing Profile")
	team = frappe.qb.DocType("Team")
	user = frappe.qb.DocType("User")
	invoice = frappe.qb.DocType("Invoice")
	return (
		frappe.qb.from_(profile)
		.join(team)
		.on(team.name == profile.team)
		.join(user)
		.on(user.name == team.owner_user)
		.select(profile.team, profile.legal_name, user.full_name, user.first_name)
		.where(profile.legal_name.like("%s team"))
		# The subquery leaves out a blank team: one NULL in a NOT IN list matches no row at all.
		.where(
			profile.team.notin(frappe.qb.from_(invoice).select(invoice.team).where(invoice.team.isnotnull()))
		)
		.run(as_dict=True)
	)


def _is_owner_team_name(row: frappe._dict) -> bool:
	"""True when the legal name is "<owner's full or first name>'s team", in any case."""
	wanted = {_folded(f"{name}'s team") for name in (row.full_name, row.first_name) if name}
	return _folded(row.legal_name) in wanted


def _folded(text: str) -> str:
	return " ".join(html.unescape(text).split()).casefold()
