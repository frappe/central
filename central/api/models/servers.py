from datetime import datetime
from typing import Literal

from pydantic import ConfigDict

from central.api.models.base import ResponseModel
from central.server_models import ActionStatus, CargoModel


class RegistryServer(ResponseModel):
	name: str
	resource_id: str
	atlas_vm_id: str | None
	title: str | None
	region: str
	status: str
	plan: str | None
	plan_title: str | None
	frappe_version: str | None
	vcpus: float
	memory_megabytes: int
	disk_gigabytes: float
	ipv6_address: str | None
	public_ipv4: str | None
	public_ipv6: str | None
	image_offering: str | None
	image_title: str | None
	image_description: str | None
	gateway_url: str | None
	state_observed_at: datetime | None
	has_wireguard_access: bool
	pending_action: str | None
	pilot_audience: str | None
	capabilities: list[str]
	is_access_locked: bool
	is_idle_sleep_available: bool
	sleep_state: str | None
	creation: datetime
	created_by: str | None
	created_by_name: str | None
	created_by_email: str | None


class RegistrySite(ResponseModel):
	name: str
	subdomain: str | None
	server: str
	url: str
	status: str
	region: str
	pending_action: str | None


class Creation(ActionStatus):
	"""A server creation the region has not accepted yet."""

	requested_by: str | None


class Registry(ResponseModel):
	"""A team's servers, self-serve sites and unfinished creations."""

	team: str
	servers: list[RegistryServer]
	sites: list[RegistrySite]
	creations: list[Creation]


class OperatorLinks(ResponseModel):
	"""Desk and Atlas form links, shown to operators only."""

	desk_url: str
	atlas_url: str | None


class RegionDetails(ResponseModel):
	display_name: str
	provider: str | None
	country_code: str | None
	has_wireguard_gateway: bool


class FirewallRuleEntry(ResponseModel):
	protocol: str
	ports: str
	cidrs: list[str]


class FirewallRules(ResponseModel):
	"""Stored allow rules. A ruleset saved without one direction keeps it as None."""

	inbound: list[FirewallRuleEntry] | None
	outbound: list[FirewallRuleEntry] | None


class ServerSshKey(ResponseModel):
	name: str
	title: str
	fingerprint: str | None


class ServerDetails(ResponseModel):
	"""One server as its page shows it. `operator_links` is set only for staff."""

	resource_id: str
	atlas_vm_id: str | None
	title: str | None
	region: str
	status: str
	plan: str | None
	plan_title: str | None
	plan_rate: float | None
	plan_currency: str | None
	plan_billing_cycle: str | None
	frappe_version: str | None
	image_offering: str | None
	application: str | None
	documentation_url: str | None
	vcpus: float
	memory_megabytes: int
	disk_gigabytes: float
	ipv6_address: str | None
	public_ipv4: str | None
	public_ipv6: str | None
	has_public_ipv6: bool
	is_firewall_enabled: bool
	firewall_rulesets: list[str]
	firewall_rules: FirewallRules | None
	is_termination_protected: bool
	has_ipv4_internet: bool
	has_wireguard_access: bool
	ssh_command: str | None
	ssh_keys: list[ServerSshKey]
	gateway_url: str | None
	creation: datetime
	created_by: str | None
	created_by_name: str | None
	created_by_email: str | None
	team_name: str
	operator_links: OperatorLinks | None
	region_details: RegionDetails


class ServerOverview(ResponseModel):
	server: ServerDetails


class MetricPoint(ResponseModel):
	"""Rates are None across a down sample or a reboot."""

	time: int
	is_up: bool
	cpu_percent: float | None
	memory_bytes: int
	disk_used_bytes: int
	disk_total_bytes: int
	disk_read_bytes_per_second: float
	disk_write_bytes_per_second: float
	received_bytes_per_second: float | None
	sent_bytes_per_second: float | None


class ServerMetrics(ResponseModel):
	"""Usage samples. `points` and `sample_interval_seconds` are present only when `available`."""

	available: bool
	points: list[MetricPoint] | None = None
	sample_interval_seconds: int | None = None


class Hostname(ResponseModel):
	hostname: str
	kind: Literal["Site", "Custom domain"]


class Region(ResponseModel):
	region: str
	status: str
	reachable: bool
	display_name: str | None
	provider: str | None
	country_code: str | None
	latitude: float
	longitude: float


class RefreshServersResponse(ResponseModel):
	synced: list[str]
	stale: list[str]
	queued: int


class OpenConsoleResponse(ResponseModel):
	url: str


class ActionError(ResponseModel):
	code: str
	title: str
	message: str
	remediation: str
	retriable: bool


class ResizeServerResponse(ResponseModel):
	"""`queued` is false when nothing had to change. The action fields come with a queued resize."""

	queued: bool
	resized: bool
	subscription: str | None = None
	action: str | None = None
	status: str | None = None
	resource_id: str | None = None
	title: str | None = None
	error: ActionError | None = None


class RenameServerResponse(ResponseModel):
	title: str


class PublicIpv4Price(ResponseModel):
	rate: float | None
	currency: str


class PublicPlanPrice(ResponseModel):
	name: str
	title: str
	category: str
	vcpus: float
	memory_gigabytes: float
	disk_gigabytes: float
	rates: dict[str, float]


class PublicPriceList(ResponseModel):
	plans: list[PublicPlanPrice]
	public_ipv4_rates: dict[str, float]


class SetServerPublicIpResponse(ResponseModel):
	is_pending: bool


class RescueState(ResponseModel):
	is_rescue_mode_enabled: bool | None
	is_in_rescue_mode: bool | None


class Kernel(ResponseModel):
	id: str
	title: str


class KernelState(ResponseModel):
	"""`kernel_id` is None when the region cannot say which kernel the server boots."""

	kernel_id: str | None
	kernels: list[Kernel]


class IdleSleep(ResponseModel):
	sleep_after_idle_seconds: int


class ImageOffering(ResponseModel):
	name: str
	title: str
	logo: str | None
	description: str | None
	available_in: str


class AtlasImage(ResponseModel):
	"""A system image as Atlas reports it. A key Atlas adds later is dropped."""

	model_config = ConfigDict(extra="ignore")

	id: str
	title: str
	architecture: str
	rootfs_size_mib: int
	created_at: int
	tags: dict[str, str]


class ImagePage(ResponseModel):
	"""One page of a region's images. Ask again with `next_offset` while it is set."""

	items: list[AtlasImage]
	next_offset: int | None


class ReadyApp(CargoModel):
	"""A ready-to-run application the region's Cargo has built an image of."""

	application: str
	title: str
	os_version: str | None
	information: str | None
	logo: str | None
	documentation: str | None
	snapshot_id: str


class PlanInclude(ResponseModel):
	resource_type: str
	quantity: float
	unit: str


class CatalogPlan(ResponseModel):
	plan: str
	title: str
	sub_category: str
	billing_cycle: str
	currency: str
	cluster: str | None
	rate: float
	includes: list[PlanInclude]


class RateCardEntry(ResponseModel):
	rate: float
	unit: str


class PlanProfile(ResponseModel):
	"""The bounds of a design-your-own server for one plan sub-category."""

	sub_category: str
	ram_ratio: int
	vcpu_steps: list[float]
	disk_steps: list[int]
	disk_min: int
	disk_max: int


class LargestVm(ResponseModel):
	vcpus: float
	memory_megabytes: int
	disk_gigabytes: float


class PlanCapacity(ResponseModel):
	gated: bool
	available: bool
	unmeasured: bool
	largest_vm: LargestVm | None


class PlanCatalog(ResponseModel):
	"""The plans a new server can take, grouped by sub-category, with the team's spend headroom and
	the image they apply to. `rate_card` is keyed by resource type."""

	team: str
	cluster: str | None
	currency: str
	tier: str | None
	max_spend: float
	current_spend: float
	available: float
	spend_limit_enforced: bool
	included_transfer_gb: int
	capacity: PlanCapacity
	plans: dict[str, list[CatalogPlan]]
	rate_card: dict[str, RateCardEntry]
	profiles: list[PlanProfile]
	image_id: str


class Snapshot(ResponseModel):
	name: str
	title: str | None
	server: str
	server_title: str
	region: str | None
	snapshot_type: str
	status: str
	size_mib: int | None
	size_gib: int
	creation: datetime
	expires_at: datetime | None
	is_free: bool
	is_billed: bool
	is_restorable: bool
	monthly_cost: float | None
	image_offering: str | None
	atlas_image_id: str | None
	error_detail: str | None
	capabilities: list[str]


class AutomaticSnapshots(ResponseModel):
	resource_id: str
	automatic: bool
	region_automatic: bool


class SnapshotList(ResponseModel):
	"""`server` is set when the list is for one server."""

	snapshots: list[Snapshot]
	currency: str
	rates: dict[str, float | None]
	free_per_server: int
	daily_retention_hours: int
	server: AutomaticSnapshots | None = None


class SnapshotPricing(ResponseModel):
	rate_per_gib: float | None
	currency: str
	free_per_server: int
	daily_retention_hours: int


class SnapshotName(ResponseModel):
	name: str


class DeleteSnapshotsResponse(ResponseModel):
	"""`failed` maps each snapshot that was not deleted to the reason."""

	deleted: list[str]
	failed: dict[str, str]


class FirewallRulesetSummary(ResponseModel):
	name: str
	title: str
	rules: FirewallRules
	last_sync_error: str | None
	server_count: int


class TeamSshKey(ResponseModel):
	name: str
	title: str
	public_key: str
	fingerprint: str
	server_count: int
	can_change: bool
	last_sync_error: str | None = None


class RotateTeamSshKeyResponse(ResponseModel):
	name: str
	fingerprint: str


class WireGuardDevice(ResponseModel):
	"""`added_by_name` and `can_delete` come with the device list."""

	name: str
	title: str
	region: str
	status: str
	added_by: str
	public_key: str
	address: str
	allowed_ips: str
	endpoint: str
	gateway_public_key: str
	creation: datetime
	added_by_name: str | None = None
	can_delete: bool | None = None


class WireGuardRegion(ResponseModel):
	name: str
	display_name: str | None


class WireGuardServer(ResponseModel):
	resource_id: str
	title: str | None
	region: str
	ipv6_address: str | None
	has_wireguard_access: bool
	is_blocked_by_firewall: bool


class WireGuardDevices(ResponseModel):
	devices: list[WireGuardDevice]
	regions: list[WireGuardRegion]
	servers: list[WireGuardServer]


class DeleteWireguardDeviceResponse(ResponseModel):
	is_removed: bool


class UsageAlertLimits(ResponseModel):
	"""Usage alert percentages that the server's Pilot holds. Zero turns an alert off."""

	cpu_usage_limit: int
	memory_usage_limit: int
	disk_space_limit: int


class BackupObject(ResponseModel):
	key: str
	size_bytes: int
	last_modified: str
	etag: str


class BackupPage(ResponseModel):
	"""Pass `next_offset` back as `offset` for the next page."""

	objects: list[BackupObject]
	folders: list[str]
	next_offset: str | None
	has_bucket: bool


class BackupDownload(ResponseModel):
	url: str


class DeleteBackupsResponse(ResponseModel):
	deleted: int
