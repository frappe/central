import re
import sys
from pathlib import Path

import yaml

CONTENT = Path(__file__).resolve().parent.parent / "content"
FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
CODE_BLOCK = re.compile(r"^```.*?^```", re.S | re.M)
LINK = re.compile(r"\]\(([^)\s]+)\)")
IMAGE_SOURCE = re.compile(r'(?:src|srcset)="([^"]+)"')
IMAGE_TAG = re.compile(r"<img\b[^>]*>")
VITEPRESS_SYNTAX = re.compile(r"^::: |<[A-Z][A-Za-z]+[\s/>]|\{\{", re.M)
CALLOUT = re.compile(r"^:::(\w+)", re.M)
INLINE_CODE = re.compile(r"`[^`\n]*`")
HTML_TAG = re.compile(r"</?([a-z][a-z0-9-]*)\b")
# The wiki drops any other tag, so a placeholder such as <site> must go in a code span.
ALLOWED_TAGS = {"picture", "source", "img", "br", "kbd", "details", "summary", "sup", "sub"}
CALLOUT_TYPES = {"note", "tip", "caution", "danger"}


def get_pages() -> list[Path]:
	return sorted(page for page in CONTENT.rglob("*.md") if "media" not in page.relative_to(CONTENT).parts)


def get_sidebar_paths() -> set[Path]:
	"""Return each page that .wiki.yml syncs, so a page left out of it is caught."""
	config = yaml.safe_load((CONTENT / ".wiki.yml").read_text())
	paths = set()
	for entry in config["sidebar"]:
		if isinstance(entry, str):
			paths.add(CONTENT / entry)
		else:
			paths.update((CONTENT / entry["autogenerate"]["directory"]).glob("*.md"))
	return paths


def resolve_link(page: Path, target: str) -> Path | None:
	path = target.split("#", 1)[0]
	if not path:
		return page
	base = CONTENT / path.lstrip("/") if path.startswith("/") else page.parent / path
	candidates = [base, base.with_suffix(".md")]
	# The wiki shows only the root index.md. A link to another folder must name a page.
	if base == CONTENT:
		candidates.append(CONTENT / "index.md")
	for candidate in candidates:
		if candidate.is_file() and candidate.suffix == ".md":
			return candidate
	return None


def check_front_matter(text: str) -> list[str]:
	match = FRONT_MATTER.match(text)
	if not match:
		return ["no front matter"]
	meta = yaml.safe_load(match.group(1)) or {}
	errors = [f"no {key} in front matter" for key in ("title", "description") if not meta.get(key)]
	if re.search(r"^# ", text[match.end() :], re.M):
		errors.append("an H1 repeats the title")
	return errors


def check_links(page: Path, text: str) -> list[str]:
	errors = []
	for target in LINK.findall(text):
		if re.match(r"[a-z]+:", target):
			continue
		if not resolve_link(page, target):
			errors.append(f"dead link {target}")
	return errors


def check_images(page: Path, text: str) -> list[str]:
	errors = [
		f"missing image {source}"
		for source in IMAGE_SOURCE.findall(text)
		if not (page.parent / source).is_file()
	]
	errors += [f"image without alt text {tag[:60]}" for tag in IMAGE_TAG.findall(text) if 'alt="' not in tag]
	return errors


def check_syntax(text: str) -> list[str]:
	errors = [f"VitePress syntax {match!r}" for match in VITEPRESS_SYNTAX.findall(text)]
	errors += [f"unknown callout {kind}" for kind in CALLOUT.findall(text) if kind not in CALLOUT_TYPES]
	tags = HTML_TAG.findall(INLINE_CODE.sub("", text))
	errors += [f"HTML tag <{tag}> outside code" for tag in tags if tag not in ALLOWED_TAGS]
	return errors


def check_page(page: Path) -> list[str]:
	text = page.read_text()
	prose = CODE_BLOCK.sub("", text)
	return (
		check_front_matter(prose) + check_links(page, prose) + check_images(page, prose) + check_syntax(prose)
	)


def main() -> int:
	"""Check docs/content before Frappe Wiki syncs it: sidebar, front matter, links, and images."""
	pages = get_pages()
	errors = [f"{page.relative_to(CONTENT)} is not in .wiki.yml" for page in set(pages) - get_sidebar_paths()]
	for page in pages:
		errors += [f"{page.relative_to(CONTENT)}: {error}" for error in check_page(page)]

	print("\n".join(errors) or f"Checked {len(pages)} pages.")
	return 1 if errors else 0


if __name__ == "__main__":
	sys.exit(main())
