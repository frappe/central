from datetime import datetime

from central.api.models.base import ResponseModel
from central.server_models import ComputeSettings


class WarpgateHost(ResponseModel):
	id: str
	title: str | None
	status: str | None


class MetalServerCredentials(ResponseModel):
	username: str | None
	password: str | None


class ServerComputeSettings(ResponseModel, ComputeSettings):
	is_offload_allowed: bool


class ServerState(ResponseModel):
	status: str


class PreviewImage(ResponseModel):
	id: str
	title: str
	architecture: str
	status: str
	enabled: bool
	rootfs_size_mib: int
	created_at: int
	tags: dict[str, str]
	hidden: bool


class ImagePreview(ResponseModel):
	"""One page of a region's System images. Ask again with `next_offset` while it is set."""

	items: list[PreviewImage]
	next_offset: int | None


class BlockedDomainConflict(ResponseModel):
	doctype: str
	name: str
	domain: str
	team: str | None


class ConnectionCheck(ResponseModel):
	reachable: bool
	error: str | None


class SetupStep(ResponseModel):
	"""One step a new site takes. Only the steps that can fail carry `error`."""

	label: str
	at: datetime | None
	error: str | None = None
