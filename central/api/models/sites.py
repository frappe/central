from datetime import date, datetime
from typing import Literal

from central.api.models.base import ResponseModel
from central.server_models import ActionStatus, ServerShape


class SiteDomain(ResponseModel):
	domain: str


class OpenTrial(ResponseModel):
	"""The owner's open trial. The site fields are left out for a caller who cannot view its team."""

	state: str
	product: str | None
	product_title: str | None
	product_logo: str | None
	site: str | None = None
	server: str | None = None
	address: str | None = None
	url: str | None = None
	ends_on: date | None = None
	deletes_on: date | None = None


class InstallTrialAppResponse(ResponseModel):
	site: str
	task_id: str | None
	status: str


class AppInstallProgress(ResponseModel):
	status: Literal["queued", "running", "success", "failed", "unreachable"]
	queue_position: int | None
	started_at: str | None
	error: str | None


class SubdomainAvailability(ResponseModel):
	subdomain: str
	available: bool
	reason: str | None


class CreateTrialTeamResponse(ResponseModel):
	team: str


class SiteState(ResponseModel):
	name: str
	status: str
	url: str
	ready: bool
	login_url: str | None
	login_pending: bool
	claimed: bool


class JourneyRegion(ResponseModel):
	title: str | None
	country_code: str | None
	latitude: float | None
	longitude: float | None


class SetupJourney(ResponseModel):
	phase: str
	subdomain: str | None
	domain: str | None
	region: JourneyRegion
	started_at: datetime | None
	eta_seconds: int | None
	reference: str | None


class OnboardingStatus(ResponseModel):
	"""`site` once the site exists, `creation` while it is being made or after it failed."""

	site: SiteState | None
	creation: ActionStatus | None
	journey: SetupJourney | None
	is_free_trial: bool


class PlanChangeRegion(ResponseModel):
	display_name: str | None
	latitude: float | None
	longitude: float | None


class PlanChangeProgress(ResponseModel):
	"""What the public waiting page shows while a site changes plan."""

	step: str
	site: str | None
	site_url: str
	plan: str | None
	current_plan: str | None
	shape: ServerShape
	current_shape: ServerShape | None
	region: PlanChangeRegion | None
	elapsed_seconds: int
	error: str | None


class BackupTrialSiteResponse(ResponseModel):
	queued: bool


class TrialBackupFile(ResponseModel):
	"""`size_bytes` is empty for the site config, because Central sends only its keys."""

	file_id: str
	kind: str
	size_bytes: int | None


class TrialBackup(ResponseModel):
	timestamp: str
	created_at: str
	files: list[TrialBackupFile]


class TrialBackupStatus(ResponseModel):
	"""`backup` is empty while the server wakes up, and when the backup last asked for `failed`."""

	failed: bool
	backup: TrialBackup | None


class ProductBranding(ResponseModel):
	title: str
	logo: str | None
	subtitle: str | None
	setup_messages: list[str]


class PressSignupResponse(ResponseModel):
	"""`login_url` signs the user in once."""

	user: str
	login_url: str


class EmailPreview(ResponseModel):
	subject: str
	html: str


class AffiliateLink(ResponseModel):
	code: str
	status: str
	link: str


class AffiliateProduct(ResponseModel):
	name: str
	title: str
	enabled: int


class AffiliateProgram(ResponseModel):
	"""`affiliate` is empty until the user joins the program."""

	affiliate: AffiliateLink | None
	cookie_days: int
	products: list[AffiliateProduct]


class AffiliateTotals(ResponseModel):
	"""The `previous_` counts cover the period before, and are empty for all time."""

	signups: int
	paying: int
	still_paying: int
	still_paying_days: int
	previous_signups: int | None
	previous_paying: int | None


class AffiliateFunnel(ResponseModel):
	signed_up: int
	started_site: int
	added_card: int
	paying: int


class AffiliateWeek(ResponseModel):
	week: str
	signups: int
	paying: int


class AffiliateSourceRow(ResponseModel):
	source: str | None
	signups: int
	paying: int


class AffiliateProductRow(ResponseModel):
	product: str | None
	signups: int
	paying: int


class AffiliateCampaign(ResponseModel):
	campaign: str | None
	source: str | None
	product: str | None
	signups: int
	paying: int
	post_url: str | None


class AffiliatePerformance(ResponseModel):
	"""Counts for the teams an affiliate referred. Groups carry IDs, and empty for no source or product."""

	totals: AffiliateTotals
	funnel: AffiliateFunnel
	weekly: list[AffiliateWeek]
	by_source: list[AffiliateSourceRow]
	by_product: list[AffiliateProductRow]
	campaigns: list[AffiliateCampaign]
