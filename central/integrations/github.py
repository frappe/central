from __future__ import annotations

import hashlib
import hmac
import time
import urllib.parse

import frappe
import jwt
import requests
from frappe import _

from central.sso import central_url

API_URL = "https://api.github.com"
WEB_URL = "https://github.com"
API_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
TIMEOUT = (5, 20)
# A Pilot waits 10 seconds for a repository token, so a slow GitHub must fail the access check early.
ACCESS_CHECK_TIMEOUT = (2, 3)
# GitHub's base permissions. It reports maintain as write, triage as read, and a custom role as its base.
WRITE_PERMISSIONS = ("admin", "write")
LOWER_PERMISSIONS = ("read", "none")
PAGE_SIZE = 100
# A deploy config is a few lines; anything larger is refused before it is parsed.
MAX_FILE_BYTES = 64 * 1024
# The name GitHub shows the deploy under on each commit.
COMMIT_STATUS_CONTEXT = "Deploy"
# GitHub refuses a longer status description.
MAX_STATUS_DESCRIPTION = 140
# The environment GitHub lists the app's deployments under, in the repository's sidebar.
DEPLOYMENT_ENVIRONMENT = "production"


class GitHubError(frappe.ValidationError):
	"""GitHub refused a call or could not be reached."""


class GitHubNotFoundError(GitHubError):
	"""GitHub knows no such record, or hides it from this token."""


class GitHubUnavailableError(GitHubError):
	"""GitHub is down, unreachable, or limits Central's calls, so its answer says nothing about the request."""


class GitHubApp:
	"""Calls to GitHub as the App or as a signed-in GitHub user. The App secrets never leave Central."""

	settings_prefix = "github_"
	callback_method = "central.api.integrations.github.oauth_callback"

	def __init__(self) -> None:
		if not self.is_configured():
			frappe.throw(_("The GitHub App is not configured in Central Settings."), GitHubError)

		self.settings = frappe.get_cached_doc("Central Settings")
		self.app_id = self.get_setting("app_id")
		self.client_id = self.get_setting("client_id")
		self.slug = self.get_setting("app_slug")

	@classmethod
	def is_configured(cls) -> bool:
		settings = frappe.get_cached_doc("Central Settings")
		return all(
			getattr(settings, f"{cls.settings_prefix}{field}")
			for field in ("app_id", "client_id", "app_slug")
		)

	@classmethod
	def callback_url(cls) -> str:
		return f"{central_url()}/api/method/{cls.callback_method}"

	def get_setting(self, field: str) -> str | None:
		return getattr(self.settings, f"{self.settings_prefix}{field}")

	def get_secret(self, field: str, raise_exception: bool = True) -> str | None:
		return self.settings.get_password(f"{self.settings_prefix}{field}", raise_exception=raise_exception)

	def get_authorize_url(self, state: str, code_challenge: str) -> str:
		query = {
			"client_id": self.client_id,
			"state": state,
			"code_challenge": code_challenge,
			"code_challenge_method": "S256",
			"redirect_uri": self.callback_url(),
		}
		return f"{WEB_URL}/login/oauth/authorize?{urllib.parse.urlencode(query)}"

	@staticmethod
	def get_installation_settings_url(installation: dict) -> str:
		"""The installation's page on GitHub, where an owner accepts permissions the App added later."""
		owner = (
			f"organizations/{installation['account']}/"
			if installation["account_type"] == "Organization"
			else ""
		)
		return f"{WEB_URL}/{owner}settings/installations/{installation['installation_id']}"

	def get_install_url(self, state: str) -> str:
		return f"{WEB_URL}/apps/{self.slug}/installations/new?{urllib.parse.urlencode({'state': state})}"

	def exchange_code(self, code: str, code_verifier: str | None = None) -> str:
		"""The user access token for an OAuth code. A code from an install has no PKCE verifier."""
		payload = {
			"client_id": self.client_id,
			"client_secret": self.get_secret("client_secret"),
			"code": code,
			"redirect_uri": self.callback_url(),
		}
		if code_verifier:
			payload["code_verifier"] = code_verifier
		body = self._request("POST", f"{WEB_URL}/login/oauth/access_token", json=payload)
		if not body.get("access_token"):
			frappe.throw(
				_("GitHub did not accept the authorization: {0}").format(body.get("error", "")), GitHubError
			)

		return body["access_token"]

	def get_user_id(self, user_token: str) -> str:
		"""The numeric ID of the signed-in GitHub user. Unlike the login, it never moves to another person."""
		return str(self._request("GET", f"{API_URL}/user", token=user_token)["id"])

	def get_user_installations(self, user_token: str) -> list[dict]:
		"""Installations of this App that the user can access, with the permissions and events each accepted."""
		return [
			{
				"installation_id": str(installation["id"]),
				"account": installation["account"]["login"],
				"account_type": installation["account"]["type"],
				"avatar_url": installation["account"].get("avatar_url", ""),
				"permissions": installation.get("permissions", {}),
				"events": installation.get("events", []),
				"is_suspended": bool(installation.get("suspended_at")),
			}
			for installation in self._paginate(f"{API_URL}/user/installations", user_token, "installations")
			if installation.get("app_id") == int(self.app_id)
		]

	def get_user_repositories(self, user_token: str, installation_id: str) -> list[dict]:
		"""Repositories of one installation that the user can access, with their admin right."""
		url = f"{API_URL}/user/installations/{int(installation_id)}/repositories"
		return [
			repository_summary(repository) for repository in self._paginate(url, user_token, "repositories")
		]

	def get_installation_repositories(self, installation_id: str) -> list[dict]:
		token = self.create_installation_token(installation_id)["token"]
		url = f"{API_URL}/installation/repositories"
		return [repository_summary(repository) for repository in self._paginate(url, token, "repositories")]

	def has_branch(self, installation_id: str, repository_id: str, full_name: str, branch: str) -> bool:
		token = self.create_installation_token(installation_id, repository_id)["token"]
		url = f"{API_URL}/repos/{full_name}/branches/{urllib.parse.quote(branch, safe='')}"
		try:
			response = requests.get(
				url, headers={**API_HEADERS, "Authorization": f"Bearer {token}"}, timeout=TIMEOUT
			)
		except requests.RequestException as error:
			frappe.throw(_("GitHub could not be reached: {0}").format(str(error)), GitHubError)

		if response.status_code == 404:
			return False
		if not response.ok:
			frappe.throw(
				_("GitHub returned HTTP {0}: {1}").format(response.status_code, response.text[:200]),
				GitHubError,
			)
		return True

	def get_file(
		self, installation_id: str, repository_id: str, full_name: str, path: str, ref: str
	) -> str | None:
		"""The text of `path` at `ref`, or None when the repository has no such file."""
		token = self.create_installation_token(installation_id, repository_id)["token"]
		url = f"{API_URL}/repos/{full_name}/contents/{urllib.parse.quote(path)}"
		headers = {
			**API_HEADERS,
			"Accept": "application/vnd.github.raw+json",
			"Authorization": f"Bearer {token}",
		}
		try:
			response = requests.get(url, headers=headers, params={"ref": ref}, timeout=TIMEOUT)
		except requests.RequestException as error:
			frappe.throw(_("GitHub could not be reached: {0}").format(str(error)), GitHubError)

		if response.status_code == 404:
			return None
		if not response.ok:
			frappe.throw(
				_("GitHub returned HTTP {0}: {1}").format(response.status_code, response.text[:200]),
				GitHubError,
			)
		if len(response.content) > MAX_FILE_BYTES:
			frappe.throw(_("{0} is larger than {1} bytes.").format(path, MAX_FILE_BYTES))
		return response.content.decode()

	def list_root(self, installation_id: str, repository_id: str, full_name: str, ref: str) -> list[dict]:
		"""The entries at the root of the repository at `ref`, each with its exact `name` and `type`."""
		token = self.create_installation_token(installation_id, repository_id)["token"]
		url = f"{API_URL}/repos/{full_name}/contents?{urllib.parse.urlencode({'ref': ref})}"
		return self._request("GET", url, token=token)

	def set_commit_status(
		self,
		installation_id: str,
		repository_id: str,
		full_name: str,
		commit: str,
		state: str,
		description: str,
		target_url: str | None = None,
	) -> None:
		"""Show the deploy's `state` (pending, success, failure or error) on `commit`."""
		token = self.create_installation_token(installation_id, repository_id, {"statuses": "write"})["token"]
		payload = {
			"state": state,
			"description": description[:MAX_STATUS_DESCRIPTION],
			"context": COMMIT_STATUS_CONTEXT,
			"target_url": target_url,
		}
		self._request("POST", f"{API_URL}/repos/{full_name}/statuses/{commit}", token=token, json=payload)

	def create_deployment(
		self, installation_id: str, repository_id: str, full_name: str, commit: str, environment_url: str
	) -> None:
		"""Record `commit` as live at `environment_url`. GitHub marks the earlier deployment inactive."""
		permissions = {"deployments": "write"}
		token = self.create_installation_token(installation_id, repository_id, permissions)["token"]

		deployment = self._request(
			"POST",
			f"{API_URL}/repos/{full_name}/deployments",
			token=token,
			# The deploy already happened, so GitHub must not wait for checks or merge the base branch first.
			json={
				"ref": commit,
				"environment": DEPLOYMENT_ENVIRONMENT,
				"auto_merge": False,
				"required_contexts": [],
				"production_environment": True,
			},
		)
		self._request(
			"POST",
			f"{API_URL}/repos/{full_name}/deployments/{deployment['id']}/statuses",
			token=token,
			json={"state": "success", "environment_url": environment_url},
		)

	def create_installation_token(
		self,
		installation_id: str,
		repository_id: str | None = None,
		permissions: dict | None = None,
		timeout: tuple[int, int] = TIMEOUT,
	) -> dict:
		"""An installation token, limited to one repository and to `permissions` when they are given. One for a
		repository has `contents: read` unless `permissions` says otherwise."""
		payload = {}
		if repository_id:
			payload["repository_ids"] = [int(repository_id)]
			permissions = permissions or {"contents": "read"}
		if permissions:
			payload["permissions"] = permissions

		body = self._request(
			"POST",
			f"{API_URL}/app/installations/{int(installation_id)}/access_tokens",
			token=self._app_jwt(),
			json=payload,
			timeout=timeout,
		)
		return {"token": body["token"], "expires_at": body["expires_at"]}

	def is_valid_webhook_signature(self, body: bytes, signature: str) -> bool:
		secret = self.get_secret("webhook_secret", raise_exception=False)
		if not secret:
			return False

		expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
		return hmac.compare_digest(expected, signature or "")

	def _app_jwt(self) -> str:
		now = int(time.time())
		# GitHub rejects an `iat` in the future, so it is set back for clock drift.
		claims = {"iat": now - 60, "exp": now + 540, "iss": self.client_id}
		return jwt.encode(claims, self.private_key, algorithm="RS256")

	@property
	def private_key(self) -> str:
		key = self.get_secret("private_key")
		# A Password input drops line breaks when a key is pasted by hand.
		if "\n" not in key.strip():
			header, _, rest = key.partition("KEY-----")
			body, _, footer = rest.rpartition("-----END")
			key = f"{header}KEY-----\n" + "\n".join(body.split()) + f"\n-----END{footer}"
		return key

	def _paginate(self, url: str, token: str, key: str) -> list[dict]:
		"""Every item of a paged GitHub list, read from `key` of each page."""
		items = []
		page = 1
		while True:
			body = self._request("GET", f"{url}?per_page={PAGE_SIZE}&page={page}", token=token)
			batch = body.get(key, [])
			items.extend(batch)
			if len(batch) < PAGE_SIZE:
				return items
			page += 1

	@staticmethod
	def _request(
		method: str,
		url: str,
		token: str | None = None,
		json: dict | None = None,
		timeout: tuple[int, int] = TIMEOUT,
	) -> dict:
		headers = dict(API_HEADERS)
		if token:
			headers["Authorization"] = f"Bearer {token}"

		try:
			response = requests.request(method, url, headers=headers, json=json, timeout=timeout)
		except requests.RequestException as error:
			frappe.throw(_("GitHub could not be reached: {0}").format(str(error)), GitHubUnavailableError)

		if not response.ok:
			frappe.throw(
				_("GitHub returned HTTP {0}: {1}").format(response.status_code, response.text[:200]),
				get_error_class(response),
			)

		return response.json()


class GitHubAccess:
	"""What GitHub says about the access of its users to the repositories of one installation. The token reads
	only metadata. Each login is read once."""

	def __init__(self, installation_id: str, repository_id: str | None = None) -> None:
		self.token = GitHubApp().create_installation_token(
			installation_id, repository_id, {"metadata": "read"}, ACCESS_CHECK_TIMEOUT
		)["token"]
		self._logins: dict[str, str | None] = {}

	def get_login(self, user_id: str) -> str | None:
		"""The user's login now, or None when the GitHub account no longer exists."""
		if user_id not in self._logins:
			try:
				self._logins[user_id] = self._get(f"/user/{int(user_id)}")["login"]
			except GitHubNotFoundError:
				self._logins[user_id] = None
		return self._logins[user_id]

	def has_write_access(self, user_id: str, full_name: str) -> bool:
		"""Whether the user can write to the repository. Raises GitHubError unless GitHub gives a clear answer."""
		login = self.get_login(user_id)
		if not login:
			return False

		answer = self._get(f"/repos/{full_name}/collaborators/{urllib.parse.quote(login)}/permission")
		permission = answer.get("permission")
		# A login can move to another account between the two calls.
		is_same_user = str((answer.get("user") or {}).get("id", user_id)) == user_id
		if not is_same_user or permission not in WRITE_PERMISSIONS + LOWER_PERMISSIONS:
			frappe.throw(_("GitHub did not confirm the access to {0}.").format(full_name), GitHubError)
		return permission in WRITE_PERMISSIONS

	def _get(self, path: str) -> dict:
		return GitHubApp._request("GET", f"{API_URL}{path}", token=self.token, timeout=ACCESS_CHECK_TIMEOUT)


def get_error_class(response: requests.Response) -> type[GitHubError]:
	"""GitHub answers a rate limit with a 403 or a 429."""
	if response.status_code == 404:
		return GitHubNotFoundError

	is_rate_limited = response.status_code == 429 or (
		response.status_code == 403
		and (
			response.headers.get("x-ratelimit-remaining") == "0"
			or "retry-after" in response.headers
			or "rate limit" in response.text.lower()
		)
	)
	return GitHubUnavailableError if is_rate_limited or response.status_code >= 500 else GitHubError


def repository_summary(repository: dict) -> dict:
	"""The same shape Pilot's own GitHub provider returns."""
	return {
		"repository_id": str(repository["id"]),
		"name": repository["name"],
		"full_name": repository["full_name"],
		"private": repository.get("private", False),
		"description": repository.get("description") or "",
		"default_branch": repository.get("default_branch") or "",
		"clone_url": repository.get("clone_url") or "",
		"is_admin": bool(repository.get("permissions", {}).get("admin")),
	}


def convert_manifest(code: str) -> dict:
	"""The new App's credentials for a one-time manifest code."""
	return GitHubApp._request("POST", f"{API_URL}/app-manifests/{code}/conversions")
