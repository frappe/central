import importlib
import inspect
import json
import re
from collections.abc import Callable
from pathlib import Path

import frappe
import yaml
from frappe import _
from frappe.exceptions import FrappeTypeError
from frappe.flow import ToolContext, tool
from MySQLdb.constants import ER

from central.api.openapi import API_GROUPS, _arguments, _public_functions, _type_hints
from central.assistant.reads import EXTRA_READS, READ_LABELS

READ_SAVEPOINT = "assistant_read"


MAX_ARGUMENT_CHARACTERS = 200


MAX_RESULT_CHARACTERS = 8000


DOCS_URL = "https://docs.frappe.io/cloud/new/"


CONSOLE_PATH = "/dashboard"


SCALARS = (str, int, float, bool, type(None))


READ_ERRORS = (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError, FrappeTypeError)


def is_plain_function(function: Callable) -> bool:
	"""No *args or **kwargs, so every accepted argument is a named, typed parameter."""
	kinds = {parameter.kind for parameter in inspect.signature(function).parameters.values()}
	return not kinds & {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}


def is_read_only(function: Callable) -> bool:
	methods = frappe.allowed_http_methods_for_whitelisted_func.get(function) or ()
	return "GET" in methods and "POST" not in methods


def build_operations() -> dict[str, Callable]:
	"""operation id -> function, for the `@public_api` functions that only read and EXTRA_READS."""
	operations = {}
	for module_name in API_GROUPS:
		module = importlib.import_module(f"central.api.{module_name}")
		for function, _hints in _public_functions(module):
			if is_read_only(function) and is_plain_function(function):
				operations[f"{module_name}.{function.__name__}"] = function

	for operation, path in EXTRA_READS.items():
		module_name, name = path.rsplit(".", 1)
		function = getattr(importlib.import_module(module_name), name)
		if function not in frappe.whitelisted or function in frappe.guest_methods:
			raise TypeError(f"{path} is not a logged-in endpoint.")
		operations[operation] = function

	if unnamed := set(operations) - set(READ_LABELS):
		raise TypeError(f"Read(s) without a name in READ_LABELS: {', '.join(sorted(unnamed))}")

	return operations


OPERATIONS = build_operations()


READ_NAMES = {READ_LABELS[operation]: operation for operation in OPERATIONS}


def get_read_description(function: Callable) -> str:
	"""The read's docstring, with every operation id in it replaced by that read's name."""
	description = inspect.getdoc(function) or ""
	for operation, label in READ_LABELS.items():
		description = description.replace(f"`{operation}`", label).replace(operation, label)
	return description[:500]


@tool
def list_reads(*, ctx: ToolContext) -> list[dict]:
	"""The reads you can run with `read`: each one's name, what it returns and its arguments."""
	reads = []
	for operation, function in OPERATIONS.items():
		properties, required = _arguments(function, _type_hints(function), {})
		reads.append(
			{
				"operation": READ_LABELS[operation],
				"description": get_read_description(function) or READ_LABELS[operation],
				"arguments": properties,
				"required": required,
			}
		)

	return reads


@tool
def read(operation: str, arguments: dict | None = None, *, ctx: ToolContext) -> str:
	"""Run one read from list_reads as the signed-in user. `arguments` holds its arguments by name."""
	function = OPERATIONS.get(READ_NAMES.get(operation, ""))
	if function is None:
		return _("Unknown read. Pass one of these names: {0}. Call list_reads for their arguments.").format(
			", ".join(READ_NAMES)
		)

	# Flow commits a tool's writes, and a read endpoint may write (a cache, a sync): undo them.
	frappe.db.savepoint(READ_SAVEPOINT)
	try:
		result = function(**clean_arguments(function, arguments or {}))
	except READ_ERRORS as error:
		frappe.clear_messages()
		return _("The read failed: {0}").format(str(error)[:300])
	finally:
		undo_read_writes()

	return json.dumps(result, default=str)[:MAX_RESULT_CHARACTERS]


def undo_read_writes() -> None:
	"""Undo a read's writes, or roll back the transaction a billing projection already ended."""
	try:
		frappe.db.rollback(save_point=READ_SAVEPOINT)
	except frappe.db.OperationalError as error:
		if error.args[0] != ER.SP_DOES_NOT_EXIST:
			raise
		frappe.db.rollback()


def get_doc_pages() -> dict[str, dict]:
	"""page -> its title, description, public URL, console path and text, from docs/content."""
	root = Path(frappe.get_app_source_path("central"), "docs", "content")
	pages = {}
	for path in sorted(root.rglob("*.md")):
		page = path.relative_to(root).with_suffix("").as_posix()
		if page.startswith("public/"):
			continue

		frontmatter, body = split_frontmatter(path.read_text(encoding="utf-8"))
		heading = next((line[2:] for line in body.splitlines() if line.startswith("# ")), page)
		console = frontmatter.get("console")
		pages[page] = {
			"page": page,
			"title": frontmatter.get("title") or heading,
			"description": frontmatter.get("description", ""),
			"docs": DOCS_URL + page.removesuffix("index"),
			"console": CONSOLE_PATH + console if console else None,
			"text": body,
		}

	return pages


def split_frontmatter(text: str) -> tuple[dict, str]:
	if not text.startswith("---\n"):
		return {}, text
	end = text.index("\n---\n", 4)
	return yaml.safe_load(text[4:end]) or {}, text[end + 5 :]


def get_topic_score(page: dict, words: set[str]) -> int:
	"""A word in the page name, title or description counts 3, a word in the text counts 1."""
	heading = f"{page['page']} {page['title']} {page['description']}".lower()
	text = page["text"].lower()
	return sum(3 * (word in heading) + (word in text) for word in words)


@tool
def read_docs(topic: str, *, ctx: ToolContext) -> dict:
	"""Find the Frappe Cloud user guide page for a topic, such as "wireguard" or "invite a member".
	Returns the best page's text, its public URL (`docs`), its console path (`console`), a `links` line for the answer, and other pages."""
	words = {
		word for word in re.findall(r"[a-z0-9]+", topic[:MAX_ARGUMENT_CHARACTERS].lower()) if len(word) > 2
	}
	ranked = sorted(get_doc_pages().values(), key=lambda page: -get_topic_score(page, words))
	if not words or not get_topic_score(ranked[0], words):
		return {"error": _("No page matches. Try another word.")}

	best = ranked[0]
	links = [f"[Read the guide]({best['docs']})"]
	if best["console"]:
		links.append(f"[Open in console]({best['console']})")
	return {
		**best,
		"text": best["text"][:MAX_RESULT_CHARACTERS],
		"links": " · ".join(links),
		"other_pages": [{"title": page["title"], "docs": page["docs"]} for page in ranked[1:4]],
	}


def clean_arguments(function: Callable, arguments) -> dict:
	"""Only named, scalar parameters of `function`, each of them short."""
	if not isinstance(arguments, dict):
		frappe.throw(_("The arguments must be an object."))

	parameters = inspect.signature(function).parameters
	cleaned = {name: value for name, value in arguments.items() if name in parameters}
	for name, value in cleaned.items():
		validate_argument(name, value)

	required = {
		name for name, parameter in parameters.items() if parameter.default is inspect.Parameter.empty
	}
	if missing := sorted(required - set(cleaned)):
		frappe.throw(_("Missing arguments: {0}.").format(", ".join(missing)))

	return cleaned


def validate_argument(name: str, value) -> None:
	if not isinstance(value, SCALARS):
		frappe.throw(_("Argument {0} must be a text, number, true, false or null.").format(name))
	if isinstance(value, str) and len(value) > MAX_ARGUMENT_CHARACTERS:
		frappe.throw(_("Argument {0} is longer than {1} characters.").format(name, MAX_ARGUMENT_CHARACTERS))
