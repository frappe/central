from datetime import date, datetime
from typing import Literal

from pydantic import ConfigDict

from central.api.models.base import ResponseModel


class Profile(ResponseModel):
	user: str
	full_name: str | None
	user_image: str | None
	email: str | None


class UpdateProfileResponse(ResponseModel):
	full_name: str


class SetProfilePhotoResponse(ResponseModel):
	user_image: str | None


class SupportServer(ResponseModel):
	name: str
	title: str | None


class TeamSummary(ResponseModel):
	"""A team the signed-in user can switch to. An operator's impersonated team has `is_impersonated`
	and `is_read_only`, and no `role` while read-only; a support session adds `support_servers`."""

	name: str
	label: str
	logo: str | None
	owner: str
	owner_email: str | None
	role: str | None
	members: int
	created: datetime
	status: str
	onboarding: list[str]
	is_impersonated: bool | None = None
	is_read_only: bool | None = None
	support_servers: list[SupportServer] | None = None


class ReceivedInvitation(ResponseModel):
	"""A pending invitation addressed to the signed-in user."""

	name: str
	team: str
	team_name: str
	role: str
	role_name: str
	invited_by: str | None
	invited_by_name: str | None
	expires_on: date
	creation: datetime


class RoleGrant(ResponseModel):
	role: str
	resource_type: str
	resource_name: str | None


class TeamMember(ResponseModel):
	user: str
	full_name: str | None
	email: str | None
	user_image: str | None
	roles: list[RoleGrant]
	status: str
	is_owner: bool


class TeamRole(ResponseModel):
	name: str
	role_name: str
	is_system: bool
	team: str | None
	capabilities: list[str]


class InvitationRow(ResponseModel):
	"""An invitation of a team, as its member managers see it."""

	name: str
	email: str
	role: str
	resource_type: str
	resource_name: str | None
	status: str
	invited_by: str | None
	expires_on: date | None
	accepted_by: str | None
	accepted_at: datetime | None
	creation: datetime


class CapabilityInfo(ResponseModel):
	name: str
	plane: str
	resource: str | None
	description: str | None


class TeamName(ResponseModel):
	name: str
	team_name: str


class SetOnboardingStepResponse(ResponseModel):
	step: str
	status: str


class SetTeamLogoResponse(ResponseModel):
	team_logo: str | None


class TransferTeamOwnershipResponse(ResponseModel):
	team: str
	owner: str


class ArchiveCheck(ResponseModel):
	key: str
	passed: bool
	count: int


class CreditBalance(ResponseModel):
	currency: str
	balance: float


class ArchiveChecks(ResponseModel):
	checks: list[ArchiveCheck]
	credit_balances: list[CreditBalance]


class ArchiveTeamResponse(ResponseModel):
	team: str
	archived: bool


class RestoreTeamResponse(ResponseModel):
	team: str
	restored: bool


class TeamStatusResponse(ResponseModel):
	team: str
	status: str


class EndSupportSessionResponse(ResponseModel):
	team: str
	ended: bool


class InvitationSummary(ResponseModel):
	"""What the join page shows for an emailed invitation link."""

	name: str
	email: str
	status: str
	team_name: str | None
	invited_by: str
	role: str | None
	expires_on: date
	has_account: bool


class SentInvitation(ResponseModel):
	"""One row of a bulk invite. `invitation` is empty and `error` says why when the row was refused."""

	email: str | None
	invitation: str | None
	error: str | None


class ResendInvitationResponse(ResponseModel):
	name: str
	expires_on: date


class RevokeInvitationResponse(ResponseModel):
	invitation: str
	revoked: bool


class AcceptInvitationResponse(ResponseModel):
	team: str
	role: str
	accepted: bool


class DeclineInvitationResponse(ResponseModel):
	invitation: str
	declined: bool


class SetTeamMemberRolesResponse(ResponseModel):
	team: str
	user: str
	roles: list[RoleGrant]


class SetTeamMemberStatusResponse(ResponseModel):
	team: str
	user: str
	status: str


class RemoveTeamMemberResponse(ResponseModel):
	team: str
	user: str
	removed: bool


class LeaveTeamResponse(ResponseModel):
	team: str
	left: bool


class CustomRole(ResponseModel):
	role: str
	role_name: str


class DeleteCustomRoleResponse(ResponseModel):
	role: str
	deleted: bool


class ActivityActor(ResponseModel):
	label: str
	kind: str
	image: str | None


class ActivityResource(ResponseModel):
	type: str
	name: str
	label: str


class ActivityEvent(ResponseModel):
	id: str
	event: str
	category: str
	occurred_at: str
	actor: ActivityActor
	sentence: str
	initiator: ActivityActor | None
	resource: ActivityResource
	status: str | None
	details: list[dict]
	error: str | None


class ActivityFeed(ResponseModel):
	"""Newest first. Pass `next_cursor` as `cursor` for the next page while it is set."""

	events: list[ActivityEvent]
	next_cursor: str | None


class Ticket(ResponseModel):
	name: str
	subject: str
	status: str
	priority: str | None
	creation: str | None
	url: str


class TicketIssue(ResponseModel):
	label: str
	is_critical: bool


class TicketCategory(ResponseModel):
	"""Pass `key` as `category` and an issue `label` as `issue_type` to `create_ticket`."""

	key: str
	label: str
	issues: list[TicketIssue]


class HelpArticle(ResponseModel):
	name: str
	title: str
	excerpt: str
	category: str | None
	url: str


class RelatedTicket(ResponseModel):
	"""`url` is empty for a teammate's ticket, which the portal opens only for the person who raised it."""

	name: str
	subject: str
	status: str | None
	raised_by: str
	url: str | None


class RelatedHelp(ResponseModel):
	articles: list[HelpArticle]
	tickets: list[RelatedTicket]


class TeamSupportAccess(ResponseModel):
	"""An open support request or access of the team. `can_answer` is true for who may
	allow or decline the request, or end the access."""

	name: str
	site: str | None
	server: str
	ticket: str
	status: str
	access_allowed_till: str | None
	can_answer: bool


class TeamTicket(ResponseModel):
	"""A Helpdesk ticket row, passed through. `url` is empty for a teammate's ticket, which the portal
	opens only for the person who raised it."""

	model_config = ConfigDict(extra="ignore")

	name: int | str
	subject: str
	status: str
	status_category: str | None
	priority: str | None
	ticket_type: str | None
	raised_by: str
	creation: str
	modified: str
	url: str | None


class APIKeyRow(ResponseModel):
	"""One of the signed-in user's API keys. Only the first characters of the key come back."""

	name: str
	title: str
	team: str
	enabled: bool
	expires_at: datetime
	last_used_at: datetime | None
	creation: datetime
	key_prefix: str
	scopes: dict[str, Literal["Read", "Write"]]


class ListAPIKeysResponse(ResponseModel):
	keys: list[APIKeyRow]
	scopes: dict[str, list[Literal["Read", "Write"]]]
	expiry_days: list[int]


class CreateAPIKeyResponse(ResponseModel):
	"""`token` is `<api key>:<api secret>`, the only copy of the secret."""

	name: str
	token: str


class OwnedTeam(ResponseModel):
	"""A team the user owns, with the checks that stop the account's deletion."""

	team: str
	team_name: str | None
	checks: list[ArchiveCheck]
	credit_balances: list[CreditBalance]


class DeletionRequest(ResponseModel):
	"""An open account deletion request. `delete_after` is empty when Frappe does not delete accounts on its own."""

	name: str
	status: str
	delete_after: datetime | None


class AccountDeletion(ResponseModel):
	teams: list[OwnedTeam]
	request: DeletionRequest | None


class DeletionRequestResponse(ResponseModel):
	request: DeletionRequest | None


class SiteAccessState(ResponseModel):
	name: str
	status: str
	site: str | None
	access_allowed_till: datetime | None


class PortalServer(ResponseModel):
	"""A server the Helpdesk portal offers in its ticket form."""

	label: str
	value: str
	team: str
	team_title: str | None
	plan: str | None
	can_allow_access: bool


class PortalSite(ResponseModel):
	"""A site the Helpdesk portal offers in its ticket form."""

	label: str
	value: str
	team: str
	team_title: str | None
	server: str
	plan: str | None
	console_url: str
	can_allow_access: bool


class PortalResources(ResponseModel):
	has_account: bool
	servers: list[PortalServer]
	sites: list[PortalSite]


class GrantCreditResponse(ResponseModel):
	ledger_entry: str
	new_balance: float
