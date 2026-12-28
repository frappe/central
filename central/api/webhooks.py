import frappe
from frappe.rate_limiter import rate_limit
from werkzeug.wrappers import Response

from central.integrations.oauth import webhook_gateway


# nosemgrep: guest-whitelisted-method -- the provider calls it; its adapter checks the signature.
@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
@rate_limit(limit=1200, seconds=60)
def receive() -> Response:
	"""The webhook URL of every provider: `?provider=<OAuth Provider>`. A provider reads the status and the
	plain body, so this returns a Response instead of Frappe's JSON."""
	provider = frappe.request.args.get("provider") or ""
	# an Error Log keeps the form, and here the form is the provider's body
	frappe.local.form_dict = frappe._dict()
	try:
		return webhook_gateway.receive(provider, frappe.request)
	except Exception as e:
		frappe.db.rollback()
		webhook_gateway.log_failure("Provider webhook could not be stored", e)
		return Response("Not stored", status=500)
