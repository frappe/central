# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt

from central.billing.report._columns import column
from central.billing.report._currency import split_currency_columns
from central.billing.report._month_figures import credit_split
from central.billing.report._paging import first_rows
from central.billing.revenue.credits import credit_lots_by_wallet
from central.billing.revenue.tax import internal_teams

MONEY_FIELDS = (
	"balance",
	"bought_left",
	"free_left",
	"free_expiring_in_30_days",
	"free_expiring_in_60_days",
	"min_balance",
)


def execute(filters: dict | None = None):
	"""The credit left in each wallet now: bought, free, and free credit that expires soon."""
	filters = frappe._dict(filters or {})
	rows = _rows(filters)
	if filters.expiring_only:
		rows = [row for row in rows if row["free_expiring_in_60_days"]]
	rows.sort(key=lambda row: (-row["free_expiring_in_30_days"], -row["balance"]))

	columns = split_currency_columns(_columns(), rows, MONEY_FIELDS)
	summary = _summary(rows)
	rows, message = first_rows(rows, _("Credit left now. Free credit is spent before bought credit."))
	return columns, rows, message, None, summary


def _rows(filters) -> list[dict]:
	conditions = {"balance": [">", 0]}
	for field in ("team", "currency"):
		if filters.get(field):
			conditions[field] = filters[field]
	wallets = frappe.get_all("Credit Wallet", filters=conditions, fields=["team", "currency", "balance"])
	if not filters.include_internal:
		internal = internal_teams()
		wallets = [wallet for wallet in wallets if wallet.team not in internal]

	teams = list({wallet.team for wallet in wallets})
	lots = credit_lots_by_wallet(teams)
	thresholds = dict(
		frappe.get_all(
			"Billing Profile", filters={"team": ["in", teams]}, fields=["team", "min_balance"], as_list=True
		)
	)
	return [_row(wallet, lots.get((wallet.team, wallet.currency), []), thresholds) for wallet in wallets]


def _row(wallet, lots: list, thresholds: dict) -> dict:
	min_balance = flt(thresholds.get(wallet.team))
	balance = flt(wallet.balance)
	split = credit_split(lots)
	next_expiry = split.pop("next_expiry")
	return {
		"team": wallet.team,
		"currency": wallet.currency,
		"balance": balance,
		**{field: flt(value, 2) for field, value in split.items()},
		"next_expiry": next_expiry,
		"min_balance": min_balance,
		# Low only when the team set a threshold and the wallet is under it.
		"status": _("Low") if min_balance and balance < min_balance else _("OK"),
	}


def _summary(rows: list) -> list[dict]:
	cards = []
	for currency in sorted({row["currency"] for row in rows}):
		mine = [row for row in rows if row["currency"] == currency]
		for label, field in (
			(_("Bought ({0})"), "bought_left"),
			(_("Free ({0})"), "free_left"),
			(_("Free Expiring in 30 Days ({0})"), "free_expiring_in_30_days"),
		):
			cards.append(
				{
					"label": label.format(currency),
					"value": sum(row[field] for row in mine),
					"datatype": "Currency",
					"currency": currency,
				}
			)
	return cards


def _columns() -> list[dict]:
	return [
		column(_("Team"), "team", "Link", 180, options="Team"),
		column(_("Balance"), "balance", "Currency", 120, options="currency"),
		column(_("Bought"), "bought_left", "Currency", 120, options="currency"),
		column(_("Free"), "free_left", "Currency", 120, options="currency"),
		column(
			_("Free Expiring in 30 Days"), "free_expiring_in_30_days", "Currency", 170, options="currency"
		),
		column(
			_("Free Expiring in 60 Days"), "free_expiring_in_60_days", "Currency", 170, options="currency"
		),
		column(_("Next Expiry"), "next_expiry", "Date", 110),
		column(_("Low-Balance Threshold"), "min_balance", "Currency", 160, options="currency"),
		column(_("Status"), "status", "Data", 80),
		column(_("Currency"), "currency", "Link", 90, options="Currency"),
	]
