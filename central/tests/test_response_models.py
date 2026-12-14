import importlib
import pkgutil
import types
import typing

import frappe
from frappe.tests import IntegrationTestCase
from pydantic import BaseModel
from werkzeug.wrappers import Response

import central

SCALARS = (str, int, float, bool, type(None))

# Endpoints that answer with something other than a JSON model, by dotted path.
NOT_JSON: dict[str, str] = {
	"central.api.openapi.document": "The OpenAPI document, a standard shape with open keys.",
}


def _load_app_modules() -> None:
	for module in pkgutil.walk_packages(central.__path__, "central."):
		if (
			".tests" in module.name
			or ".patches" in module.name
			or module.name.split(".")[-1].startswith("test_")
		):
			continue
		importlib.import_module(module.name)


def _is_model_answer(annotation) -> bool:
	"""A model, a scalar, or a list, mapping or union of those. A bare `dict` or `Any` is not."""
	if annotation in SCALARS:
		return True
	if isinstance(annotation, type):
		# A raw `Response` is a file or a standard document, not a JSON answer.
		return issubclass(annotation, BaseModel | Response)

	origin, arguments = typing.get_origin(annotation), typing.get_args(annotation)
	if origin in (typing.Union, types.UnionType):
		return all(_is_model_answer(member) for member in arguments)
	if origin is list and arguments:
		return _is_model_answer(arguments[0])
	if origin is dict and len(arguments) == 2:
		return arguments[0] is str and _is_model_answer(arguments[1])

	return False


class TestResponseModels(IntegrationTestCase):
	def test_every_whitelisted_endpoint_answers_a_model(self):
		_load_app_modules()
		untyped = []
		for function in frappe.whitelisted:
			path = f"{function.__module__}.{function.__qualname__}"
			if not function.__module__.startswith("central.") or path in NOT_JSON:
				continue
			try:
				answer = typing.get_type_hints(function).get("return", typing.Any)
			except NameError:
				answer = function.__annotations__.get("return", typing.Any)
			if not _is_model_answer(answer):
				untyped.append(f"{path} -> {answer}")

		self.assertEqual([], sorted(untyped))

	def test_a_model_refuses_an_unknown_key(self):
		from central.api.models.base import ResponseModel

		class Answer(ResponseModel):
			name: str

		with self.assertRaises(ValueError):
			Answer(name="one", extra="two")

	def test_an_unset_optional_key_stays_out_of_the_answer(self):
		from central.api.models.base import ResponseModel

		class Answer(ResponseModel):
			name: str
			url: str | None = None

		self.assertEqual({"name": "one"}, Answer(name="one").__json__())
		self.assertEqual({"name": "one", "url": None}, Answer(name="one", url=None).__json__())
