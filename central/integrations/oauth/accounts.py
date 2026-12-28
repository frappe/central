"""Connect the account that the provider names on the sign-in callback, such as a QuickBooks company."""

import requests

from central.integrations.oauth.adapters import get_adapter
from central.integrations.oauth.oauth import refuse_with
from central.integrations.oauth.routes import check_route, make_webhook_secret, save_route
from central.integrations.oauth.sites import CallingSite

# Refusal codes: Pilot passes on only the error text, and the site shows its own message for each
ACCOUNT_MISSING = "account_missing"  # the callback named no account
ACCOUNT_NOT_PROVED = "account_not_proved"  # the token cannot read the account
ACCOUNT_CHECK_FAILED = "account_check_failed"  # the provider did not answer the check


def check_account(provider: str, owner: dict) -> None:
	"""Refuse before the code is swapped, so a refused sign-in leaves the connected site's tokens alone."""
	if not owner.get("account_id"):
		refuse_with(ACCOUNT_MISSING)
	check_route(provider, owner["account_id"], CallingSite.from_sign_in(owner))


def connect_account(provider: str, access_token: str, owner: dict) -> dict:
	"""Prove the account with the new token, then route its webhooks to the site of the sign-in."""
	account_id = owner["account_id"]
	try:
		is_proved = get_adapter(provider).is_account_of_token(access_token, account_id)
	except (requests.RequestException, ValueError):
		refuse_with(ACCOUNT_CHECK_FAILED)
	if not is_proved:
		refuse_with(ACCOUNT_NOT_PROVED)

	webhook_secret = make_webhook_secret()
	save_route(provider, account_id, CallingSite.from_sign_in(owner), webhook_secret)
	return {"account_id": account_id, "webhook_secret": webhook_secret}
