# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""What a wallet pays of a bill, worked out without writing anything.

The collector spends this draw, and the top-up ask reads it to know how much purchased
credit a bill still needs.
"""

import math

import frappe

# What is left owed below this is treated as paid.
PAID_TOLERANCE = 0.005


def plan_draw(lots: list, collectable: float, gst_due: float, gst_left: float) -> frappe._dict:
	"""What `lots` pay of `collectable`, of which `gst_due` is GST, in the order they are spent.

	Credit with GST already paid on it (a top-up) pays the bill's net amount, and that GST
	(`gst_left` in all) pays the GST on it. Any other credit (promotional, a refund) pays
	the bill as it stands, GST included. `owed` is what the card or UPI is left with,
	`gst_spare` the top-up GST this draw did not use, and `gst_unpaid` the GST its top-up
	lots needed that `gst_left` did not have."""
	gst_per_net = get_gst_per_net(collectable, gst_due)
	owed, wallet, advance, gst, gst_needed = collectable, 0.0, 0.0, 0.0, 0.0
	for lot in lots:
		if owed <= PAID_TOLERANCE:
			break
		if lot.remaining <= 0:
			continue
		if lot.paid_in and gst_per_net:
			net = min(lot.remaining, owed / (1 + gst_per_net))
			gst_needed += net * gst_per_net
			tax = min(net * gst_per_net, max(gst_left - gst, 0))
			wallet, advance, gst, owed = wallet + net, advance + net, gst + tax, owed - net - tax
		else:
			use = min(lot.remaining, owed)
			wallet, owed = wallet + use, owed - use
			if lot.paid_in:
				advance += use
	return frappe._dict(
		wallet=frappe.utils.flt(wallet, 2),
		advance=frappe.utils.flt(advance, 2),
		gst=frappe.utils.flt(gst, 2),
		owed=max(owed, 0.0),
		gst_spare=max(gst_left - gst, 0.0),
		gst_unpaid=max(frappe.utils.flt(gst_needed - gst, 2), 0.0),
	)


def get_charge_shares(
	team: str, currency: str, drafts: list[dict], opens_on, collectable: float, gst_due: float
) -> frappe._dict:
	"""What the card or UPI is asked for of each charge on its own, once the wallet has paid its part
	the way the collector draws it: GST paid with top-ups counts, credit without it pays its own GST.

	The collector draws the wallet when it opens an invoice. The unissued `drafts` (`collectable` and
	`gst` each), then the invoice of `collectable`, of which `gst_due` is GST, open on `opens_on` and
	draw the wallet in that order (`get_charges`), less promotional credit that expires by then.
	`drafts` holds each draft's share, `invoice` the invoice's and `total` all of them."""
	lots, gst_left = get_wallet_on(team, currency, opens_on)
	charges = get_charges(drafts, collectable, gst_due)
	owed = [frappe.utils.flt(draw.owed, 2) for draw in draw_in_order(lots, charges, gst_left)]
	return frappe._dict(drafts=owed[:-1], invoice=owed[-1], total=frappe.utils.flt(sum(owed), 2))


def get_charges(drafts: list[dict], collectable: float, gst_due: float) -> list[dict]:
	"""The charges in the order the collector opens them and draws the wallet for them: the unissued
	`drafts` (`collectable` and `gst` each), then the invoice of `collectable`, of which `gst_due` is GST."""
	return [*drafts, {"collectable": collectable, "gst": gst_due}]


def draw_in_order(lots: list, charges: list[dict], gst_left: float) -> list[frappe._dict]:
	"""The draw of each of `charges` (`collectable` and `gst` each) from `lots`, in order. Each charge
	draws what the charges before it leave of the lots and of the top-up GST `gst_left`."""
	draws = []
	for charge in charges:
		draw = plan_draw(lots, charge["collectable"], charge["gst"], gst_left)
		lots, gst_left = _left_after(lots, draw.wallet), draw.gst_spare
		draws.append(draw)
	return draws


def get_wallet_on(team: str, currency: str, date) -> tuple[list, float]:
	"""The wallet's credit lots and top-up GST balance as the collector reads them on `date`.
	Promotional credit that expires by then is left out."""
	from central.billing.revenue import credits

	return _unexpired(credits.credit_lots(team, currency), date), credits.advance_gst_balance(team, currency)


def _unexpired(lots: list, date) -> list:
	on = frappe.utils.getdate(date)
	return [lot for lot in lots if not lot.expires_on or frappe.utils.getdate(lot.expires_on) > on]


def _left_after(lots: list, spent: float) -> list:
	"""`lots` with `spent` taken from them. `plan_draw` empties each lot before it takes from the next."""
	left = []
	for lot in lots:
		take = min(max(lot.remaining, 0), spent)
		spent -= take
		left.append(frappe._dict(lot, remaining=lot.remaining - take))
	return left


class TopUpAsk:
	"""The least purchased credit, in whole steps, that makes the wallet pay each of `charges`
	(`collectable` and `gst` each), drawn in that order, such as unissued drafts and then a bill.

	The cover formula gives a credit that pays one charge (one step more when the 2-dp rounding
	of the draw misses by 0.01), and the search starts at the cover of each charge on what the
	charges before it leave, added up. With several charges that sum can be too little, because the
	top-up changes how GST and promotional credit split between them, so the search goes up from it
	until a credit pays (`_first_paying`). The sum can also be more than needed: when the GST left is
	short, older top-ups pay less and promotional credit more. So the steps below the first credit
	that pays are searched with the collector's own draw."""

	def __init__(self, lots: list, charges: list[dict], gst_left: float, top_up_rate: float):
		self.lots, self.charges = lots, charges
		self.gst_left, self.top_up_rate = gst_left, top_up_rate

	def credit(self, step: int) -> int | None:
		pays = math.ceil(frappe.utils.flt(self._cover(), 2) / step)
		if not pays:
			return 0
		pays = self._first_paying(pays, step)
		if pays is None:
			return None
		short = 0
		while pays - short > 1:
			mid = (pays + short) // 2
			pays, short = (mid, short) if self.is_paid_with(mid * step) else (pays, mid)
		return pays * step

	def _cover(self) -> float:
		draws = draw_in_order(self.lots, self.charges, self.gst_left)
		return sum(
			credit_to_cover(draw, charge["collectable"], charge["gst"], self.top_up_rate)
			for draw, charge in zip(draws, self.charges, strict=True)
		)

	def _first_paying(self, pays: int, step: int) -> int | None:
		"""A step from `pays` that pays the charges: each try is twice as far from `pays` as the last,
		up to `_paying_bound`. None when the bound does not pay either, so no credit does (a charge's
		GST and the top-up GST disagree)."""
		bound, jump = self._paying_bound(step), 1
		while pays < bound:
			if self.is_paid_with(pays * step):
				return pays
			pays, jump = pays + jump, jump * 2
		return bound if self.is_paid_with(bound * step) else None

	def _paying_bound(self, step: int) -> int:
		"""Steps of credit that pay every charge whenever some credit does.

		Drawn last, the credit pays at most the net of each charge, and its GST at most the GST of each
		charge, whatever the older lots pay. So credit that reaches the sum of the charges, with GST at
		the top-up rate that reaches the sum of their GST, pays them all, and one step more absorbs the
		2-dp rounding. Without top-up GST more credit adds no GST, so the sum of the charges is the bound."""
		collectable = sum(max(frappe.utils.flt(charge["collectable"]), 0) for charge in self.charges)
		gst = sum(max(frappe.utils.flt(charge["gst"]), 0) for charge in self.charges)
		needed = max(collectable, gst / self.top_up_rate if self.top_up_rate else 0)
		return math.ceil(needed / step) + 1

	def is_paid_with(self, credit: float) -> bool:
		"""Whether the wallet pays every charge once `credit`, with its GST, is added last."""
		top_up = frappe._dict(remaining=credit, paid_in=1)
		gst_left = self.gst_left + frappe.utils.flt(credit * self.top_up_rate, 2)
		draws = draw_in_order([*self.lots, top_up], self.charges, gst_left)
		return all(
			frappe.utils.flt(charge["collectable"], 2) <= 0 or is_paid_by(draw, charge["collectable"])
			for draw, charge in zip(draws, self.charges, strict=True)
		)


def credit_to_cover(draw: frappe._dict, collectable: float, gst_due: float, top_up_rate: float) -> float:
	"""Purchased credit that, spent after the wallet in `draw`, pays what it left owed.

	New credit never expires, so it is spent last. Purchased credit pays the bill's net and
	top-up GST pays its GST, so all purchased credit together must reach the net of what it
	pays, and all top-up GST the GST of that. Older lots use the new GST first."""
	if frappe.utils.flt(draw.owed, 2) <= 0:
		return 0.0
	gross = draw.owed + draw.advance + draw.gst
	net = gross / (1 + get_gst_per_net(collectable, gst_due))
	needed = net - draw.advance
	if top_up_rate:
		needed = max(needed, (gross - net - draw.gst - draw.gst_spare) / top_up_rate)
	return needed


def has_credit_without_gst(lots: list, gst_left: float, top_up_rate: float) -> bool:
	"""Whether some purchased credit in `lots` was bought without its GST: the GST balance is
	below what the lots carry at the top-up rate, past each lot's rounding."""
	purchased = [lot.remaining for lot in lots if lot.paid_in and lot.remaining > 0]
	return sum(purchased) * top_up_rate - gst_left > PAID_TOLERANCE * len(purchased)


def is_paid_by(draw: frappe._dict, collectable: float) -> bool:
	"""Whether `draw` pays all of `collectable`, as the collector rounds it."""
	return draw.wallet > 0 and frappe.utils.flt(collectable - draw.wallet - draw.gst, 2) <= 0


def gst_still_due(doc, due: float) -> float:
	"""The GST share of what is still due. Earlier credit paid GST in proportion to what it paid."""
	collectable = frappe.utils.flt(doc.total) - frappe.utils.flt(doc.tds_amount)
	if collectable <= 0:
		return 0.0
	return frappe.utils.flt(doc.output_tax_amount) * due / collectable


def get_gst_per_net(collectable: float, gst_due: float) -> float:
	net_due = collectable - gst_due
	return gst_due / net_due if gst_due and net_due > 0 else 0
