from datetime import datetime

from central.api.models.base import ResponseModel


class RepositoryConnection(ResponseModel):
	state: str
	sign_in_url: str


class ConnectedDeployApp(ResponseModel):
	name: str
	repository: str
	branch: str
	domain: str | None


class DeployAppSummary(ResponseModel):
	name: str
	repository: str
	branch: str
	status: str | None
	region: str | None
	domain: str | None
	virtual_machine: str | None
	creation: datetime


class DeployTask(ResponseModel):
	method_title: str
	status: str
	start: datetime | None
	end: datetime | None


class DeployRequestDetails(ResponseModel):
	name: str
	deploy_app: str
	commit: str
	status: str | None
	error: str | None
	creation: datetime
	tasks: list[DeployTask]
	build_log: str
	release_log: str


class BuildPayload(ResponseModel):
	"""What the deploy agent needs to build a commit. `secrets` maps each secret name the team set to its value."""

	deploy_request: str
	repository: str
	commit: str
	token: str
	health_path: str
	health_timeout: int
	secrets: dict[str, str | None]


class BuildReportResponse(ResponseModel):
	cancel: bool
