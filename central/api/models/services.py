from datetime import datetime
from typing import Any

from pydantic import ConfigDict

from central.api.models.base import ResponseModel
from central.server_models import CargoModel


class GroveModel(ResponseModel):
	"""Data that Grove sends. A key that Grove adds later is dropped, not refused."""

	model_config = ConfigDict(extra="ignore")


class NameResponse(ResponseModel):
	name: str


class AIRateLimit(GroveModel):
	model_key: str | None = None
	geography: str | None = None
	metric: str
	window: str
	value: int


class AISpend(GroveModel):
	month_spent: float
	capped: float
	committed: float
	spend_limit: float
	limits: list[AIRateLimit]
	limit_scope: str | None = None
	suspended: bool | None = None
	log_payloads: bool | None = None


class AIGeography(GroveModel):
	name: str
	label: str
	endpoint: str | None
	is_default: bool


class AIDayTotal(ResponseModel):
	day: str
	requests: int
	tokens: int
	cost: float


class AIMonthUsage(GroveModel):
	requests: int
	tokens: int
	cost: float
	from_date: str
	to_date: str
	as_of: str | None
	daily: list[AIDayTotal]


class AIBillingRate(ResponseModel):
	currency: str
	rate: float
	rate_date: str
	month: str


class AIState(ResponseModel):
	"""The team's AI. Only `enabled` is set while AI is off, and only the alert share while Grove is down."""

	enabled: bool
	unavailable: bool | None = None
	key_handover_pending: bool | None = None
	key_cap_alert_percent: int | None = None
	spend: AISpend | None = None
	usage: AIMonthUsage | None = None
	awaiting_first_request: bool | None = None
	geographies: list[AIGeography] | None = None
	billing_rate: AIBillingRate | None = None


class AIApiKey(ResponseModel):
	name: str
	title: str | None
	status: str | None
	creation: str | None
	masked: str | None
	geography: str | None
	gateway_url: str | None
	cap: float | None
	month_spent: float | None


class AIModel(ResponseModel):
	name: str
	provider: str | None
	provider_display_name: str | None
	model_id: str | None
	display_name: str | None
	zero_data_retention: bool
	input_modalities: list[str]
	output_modalities: list[str]
	dialects: list[str]


class MintedKey(ResponseModel):
	name: str
	label: str
	geography: str
	gateway_url: str
	api_key: str
	models: list[AIModel]


class PromptLogging(ResponseModel):
	log_payloads: bool


class KeyCapAlert(ResponseModel):
	key_cap_alert_percent: int


class UsagePull(GroveModel):
	"""`figures` is Grove's raw figures blob, read afresh after the pull."""

	sync: str | None
	figures: dict[str, Any] | None = None


class AIUsageTotals(GroveModel):
	requests: int
	tokens: int
	cost: float


class AIUsageModel(AIUsageTotals):
	model: str


class AIUsageDay(AIUsageModel):
	day: str


class AIUsage(ResponseModel):
	period: str
	from_date: str
	to_date: str
	as_of: str | None
	totals: AIUsageTotals
	models: list[AIUsageModel]
	daily: list[AIUsageDay]


class StorageRegion(ResponseModel):
	region: str
	display_name: str | None
	provider: str | None
	country_code: str | None
	latitude: float | None
	longitude: float | None


class StorageBucket(ResponseModel):
	name: str
	bucket_name: str | None
	region: str | None
	status: str
	endpoint_url: str | None
	access_key: str | None
	creation: datetime


class ObjectStorage(ResponseModel):
	regions: list[StorageRegion]
	buckets: list[StorageBucket]


class BucketUsage(CargoModel):
	"""A None cap means uncapped."""

	used_bytes: int
	object_count: int
	quota_bytes: int | None
	quota_objects: int | None


class BucketObject(ResponseModel):
	key: str
	size_bytes: int
	last_modified: str
	etag: str


class BucketObjectPage(ResponseModel):
	objects: list[BucketObject]
	folders: list[str]
	next_offset: str | None
	has_bucket: bool | None = None


class ObjectUrl(ResponseModel):
	url: str


class DeletedObjects(ResponseModel):
	deleted: int


class BucketCredentials(ResponseModel):
	"""The only answer that carries the bucket's secret."""

	name: str
	bucket_name: str | None
	region: str | None
	endpoint_url: str | None
	access_key: str | None
	secret_access_key: str | None


class BucketQuota(ResponseModel):
	name: str
	size_gib: int
	max_objects: int


class BucketAllowedOrigins(ResponseModel):
	name: str
	allowed_origins: list[str]
