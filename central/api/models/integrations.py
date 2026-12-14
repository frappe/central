from pydantic import ConfigDict

from central.api.models.base import ResponseModel


class LinkResponse(ResponseModel):
	url: str


class TokenResponse(ResponseModel):
	token: str


class Heartbeat(ResponseModel):
	ok: bool
	team: str
	pilot_credential_id: str
	server_time: str


class PilotConfig(ResponseModel):
	jwks_url: str
	audience_id: str


class ServerAccess(ResponseModel):
	is_locked: bool


class DatumToken(ResponseModel):
	"""`endpoint` is empty while the region has no telemetry host."""

	token: str
	expires_in: int
	resource_id: str
	endpoint: str | None


class GroveDatumToken(ResponseModel):
	token: str
	expires_in: int


class DnsRecord(ResponseModel):
	type: str
	host: str
	value: str


class DomainRecords(ResponseModel):
	"""`cname` is left out for a site in the regional zone, which needs no records."""

	cname: list[DnsRecord] | None = None


class Enrollment(ResponseModel):
	auth_token: str
	central_endpoint: str
	jwks_url: str
	audience_id: str


class SignUpWithInvitationResponse(ResponseModel):
	user: str
	team: str


class EmailSignInStart(ResponseModel):
	authorize_url: str
	client_id: str
	scopes: list[str]


class OAuthToken(ResponseModel):
	"""The provider's token response, passed through whole, because the site reads keys that differ by provider."""

	model_config = ConfigDict(extra="allow")

	access_token: str


class StateDeliveryReceipt(ResponseModel):
	"""`queued` and `resource_id` for an Atlas report, `recorded` and `service_detail` for a Cargo
	report, and `queued` with the `ignored` reason for a report that changes nothing."""

	queued: bool | None = None
	resource_id: str | None = None
	ignored: str | None = None
	recorded: bool | None = None
	service_detail: str | None = None


class GitHubConnectionSummary(ResponseModel):
	account: str
	repositories: list[str]


class GitHubStatus(ResponseModel):
	available: bool
	connections: list[GitHubConnectionSummary]


class GitHubRepository(ResponseModel):
	repository_id: str
	name: str
	full_name: str
	private: bool
	description: str
	default_branch: str
	clone_url: str
	is_admin: bool


class GitHubInstallationToken(ResponseModel):
	token: str
	expires_at: str


class GitHubUserInstallation(ResponseModel):
	"""`permissions` maps each GitHub permission the installation accepted to its level, as GitHub names them."""

	installation_id: str
	account: str
	account_type: str
	avatar_url: str
	permissions: dict[str, str]
	events: list[str]
	is_suspended: bool


class ConnectionAttemptState(ResponseModel):
	"""An expired attempt has only `is_expired` and `return_url`."""

	is_expired: bool
	return_url: str | None
	server: str | None = None
	team: str | None = None
	is_authorized: bool | None = None
	authorize_url: str | None = None
	install_url: str | None = None
	installations: list[GitHubUserInstallation] | None = None
	granted_repository_ids: list[str] | None = None


class CompleteGitHubConnectionResponse(ResponseModel):
	return_url: str | None


class GitHubAppManifestForm(ResponseModel):
	"""`manifest` is the JSON text GitHub reads from the form."""

	action: str
	manifest: str


class SendCodeResponse(ResponseModel):
	message: str


class VerifyCodeResponse(ResponseModel):
	"""`needs_name` alone when a new account has no name yet, else the signed-in `user` and the new session's `csrf_token`."""

	needs_name: bool | None = None
	user: str | None = None
	csrf_token: str | None = None
