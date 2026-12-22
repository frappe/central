import frappe


def execute() -> None:
	"""Setups refused for the card's country are now given back at the gateway. Those refused
	before took no authorisation, so they count as released, and the retry job does not ask an
	operator to remove each card by hand. Their cards stay attached on Stripe, but Central never
	charges a Failed method."""
	frappe.db.set_value(
		"Payment Method",
		{
			"status": "Failed",
			"failure_code": ["in", ["card_country_not_supported", "foreign_card_not_supported"]],
			"validated_at": ["is", "not set"],
			"setup_released_at": ["is", "not set"],
		},
		"setup_released_at",
		frappe.utils.now_datetime(),
		update_modified=False,
	)
