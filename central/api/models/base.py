from typing import Any

from pydantic import BaseModel, ConfigDict


class ResponseModel(BaseModel):
	"""The checked answer of a whitelisted endpoint.

	Building it validates the answer, so a wrong or missing field fails in the endpoint. Frappe sends it
	through `__json__`. A field with a default that the endpoint did not set stays out of the answer."""

	model_config = ConfigDict(extra="forbid")

	def __json__(self) -> dict[str, Any]:
		# Python mode keeps dates and decimals for Frappe's encoder, so they keep their current format.
		return self.model_dump(exclude_unset=True)
