"""Analysis handbook: parse ``handbook.md`` for the in-app «Handbuch» view.

The Markdown file is the single source. GitHub renders it as is; the dashboard
splits it into anchored sections, shows the whole handbook and explains single
sections in small hints next to complex figures.

Conventions inside ``handbook.md``:

- A line ``<a id="..."></a>`` starts a section. A heading (``##`` chapter or
  ``###`` section) may follow; without one the section is a passage whose title
  is the bold lead of its first paragraph.
- Code is referenced by symbol, not by line: ``[dcf.py](dcf.py#_compute)``,
  ``[dcf.py](dcf.py#_compute.terminal)`` or ``[tests/test_x.py](../../tests/test_x.py#test_y)``.
  Paths are relative to this package. The line is looked up in the running code
  and the link points to that line on GitHub.
- An image stands alone on its line: ``![Alt text](file.svg)``.
"""

from __future__ import annotations

import ast
import functools
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
HANDBOOK_PATH = PACKAGE_DIR / "handbook.md"
REPOSITORY_URL = "https://github.com/FelixSchramm/stock_treemap/blob/main/"
PACKAGE_PATH = "src/portfolio_dashboard"

_ANCHOR = re.compile(r'<a id="([a-z0-9-]+)"></a>')
_HEADING = re.compile(r"(#{1,3}) (.+)")
_LEAD = re.compile(r"^\*\*(.+?)\.\*\*\s*")
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)")
_NUMBER = re.compile(r"^\d+(\.\d+)* ")
_FORMULA = re.compile(r"^\$\$\n(.+?)\n\$\$$", re.S | re.M)


@dataclass(frozen=True)
class Section:
    """One anchored part of the handbook.

    :param anchor: Stable id from ``<a id="..."></a>``.
    :param level: 2 for a chapter, 3 for a section, 0 for a passage without heading.
    :param title: Heading text, or the bold lead of a passage.
    :param body: Markdown below the heading, as written in ``handbook.md``.
    :param place: Heading of the section that holds this one, e.g. ``4.6 RSI (14)``.
    """

    anchor: str
    level: int
    title: str
    body: str
    place: str


@dataclass(frozen=True)
class Summary:
    """Short explanation of a section for a hint.

    :param anchor: Section anchor.
    :param title: Name of the figure without chapter number.
    :param text: First paragraph without bold lead and without links.
    :param formula: First display formula (LaTeX), or None.
    :param label: Chapter number and title, e.g. ``4.6 RSI (14)`` or ``6.5 Reverse DCF``.
    """

    anchor: str
    title: str
    text: str
    formula: str | None
    label: str


@dataclass(frozen=True)
class Image:
    """Picture that stands alone on its line in ``handbook.md``.

    :param alt: Alternative text.
    :param path: Image file inside this package.
    """

    alt: str
    path: Path


@dataclass(frozen=True)
class Handbook:
    """Parsed handbook.

    :param title: Document title (first-level heading).
    :param intro: Markdown before the first anchor.
    :param sections: Anchored sections in document order.
    """

    title: str
    intro: str
    sections: tuple[Section, ...]

    def section(self, anchor: str) -> Section:
        """Return the section with ``anchor``.

        :param anchor: Section anchor.
        :return: The section.
        :raises KeyError: If no section has this anchor.
        """
        for section in self.sections:
            if section.anchor == anchor:
                return section
        raise KeyError(anchor)


def parse(text: str) -> Handbook:
    """Split handbook Markdown into title, introduction and anchored sections.

    :param text: Content of ``handbook.md``.
    :return: The parsed handbook.
    :raises ValueError: If an anchor repeats or a heading has no anchor.
    """
    title, intro, parts = "", [], []
    for line in text.splitlines():
        anchor = _ANCHOR.fullmatch(line)
        heading = _HEADING.fullmatch(line)
        if anchor:
            parts.append([anchor.group(1), 0, None, []])
        elif heading and len(heading.group(1)) == 1:
            title = heading.group(2)
        elif heading:
            if not parts or parts[-1][2] is not None or parts[-1][3]:
                raise ValueError(f"Überschrift ohne Anker: {line}")
            parts[-1][1:3] = len(heading.group(1)), heading.group(2)
        elif parts:
            parts[-1][3].append(line)
        else:
            intro.append(line)
    sections, seen, place = [], set(), ""
    for anchor, level, heading, lines in parts:
        if anchor in seen:
            raise ValueError(f"Anker doppelt: {anchor}")
        seen.add(anchor)
        body = "\n".join(lines).strip()
        if level:
            place = heading
        lead = _LEAD.match(_paragraphs(body)[0]) if body else None
        sections.append(Section(anchor, level, heading or (lead.group(1) if lead else anchor),
                                body, place))
    return Handbook(title, "\n".join(intro).strip(), tuple(sections))


def _paragraphs(body: str) -> list[str]:
    """Split Markdown into blocks separated by blank lines.

    :param body: Markdown text.
    :return: Non-empty blocks.
    """
    return [block.strip() for block in re.split(r"\n\s*\n", body) if block.strip()]


def summary(section: Section) -> Summary:
    """Explain ``section`` in a few lines: first plain paragraph and first formula.

    :param section: Handbook section.
    :return: Title without chapter number, definition text, formula and label.
    """
    text = next((block for block in _paragraphs(section.body)
                 if not block.startswith(("$$", "|", "-", "!", "<", "#"))), "")
    text = _LINK.sub(r"\1", _LEAD.sub("", text, count=1))
    formula = _FORMULA.search(section.body)
    title = _NUMBER.sub("", section.title)
    number = _NUMBER.match(section.place)
    label = f"{number.group(0)}{title}" if number else title
    return Summary(section.anchor, title, text, formula.group(1) if formula else None, label)


@functools.cache
def code_line(path: Path, symbol: str) -> int | None:
    """Find the line where ``symbol`` is defined in a Python file.

    ``a.b`` looks for ``b`` inside the class or function ``a``. Inside a class
    only its direct members count, inside a function also nested assignments.

    :param path: Python source file.
    :param symbol: Dotted name such as ``rsi``, ``TechnicalSignals.rsi_label``
        or ``_compute.terminal``.
    :return: 1-based line number, or None if the file or name is missing.
    """
    try:
        node = _module(str(path))
    except (OSError, SyntaxError):
        return None
    for name in symbol.split("."):
        node = _member(node, name)
        if node is None:
            return None
    return node.lineno


@functools.cache
def _module(path: str) -> ast.Module:
    """Parse a Python file once per process.

    :param path: File path.
    :return: Module syntax tree.
    """
    return ast.parse(Path(path).read_text(encoding="utf-8"))


def _member(scope: ast.AST, name: str) -> ast.stmt | None:
    """Return the first statement in ``scope`` that defines ``name``.

    :param scope: Module, class or function node.
    :param name: Unqualified name.
    :return: Defining statement, or None.
    """
    nested = isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
    candidates = ast.walk(scope) if nested else iter(scope.body)
    found = [node for node in candidates if node is not scope and _defines(node, name)]
    return min(found, key=lambda node: node.lineno, default=None)


def _defines(node: ast.AST, name: str) -> bool:
    """Tell whether a statement defines ``name``.

    :param node: Syntax node.
    :param name: Unqualified name.
    :return: True for a matching function, class or assignment.
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name == name
    if isinstance(node, ast.Assign):
        return any(isinstance(t, ast.Name) and t.id == name for t in node.targets)
    if isinstance(node, ast.AnnAssign):
        return isinstance(node.target, ast.Name) and node.target.id == name
    return False


def repository_path(target: str) -> str:
    """Translate a link target relative to this package into a repository path.

    :param target: Relative link such as ``dcf.py`` or ``../../docs/X.md``.
    :return: Path from the repository root, e.g. ``src/portfolio_dashboard/dcf.py``.
    """
    return posixpath.normpath(posixpath.join(PACKAGE_PATH, target))


def resolve_link(text: str, target: str) -> tuple[str, str]:
    """Turn a relative handbook link into link text and an absolute URL.

    Code references gain their current line, e.g. ``dcf.py:146``. In-page
    anchors and absolute URLs stay unchanged.

    :param text: Link text.
    :param target: Link target from ``handbook.md``.
    :return: Link text and target for the dashboard.
    """
    if target.startswith(("#", "http://", "https://")):
        return text, target
    path, _, symbol = target.partition("#")
    url = REPOSITORY_URL + repository_path(path)
    if symbol and path.endswith(".py"):
        line = code_line(PACKAGE_DIR / path, symbol)
        if line is not None:
            return f"{text}:{line}", f"{url}#L{line}"
    return text, url


def resolve_links(markdown: str) -> str:
    """Rewrite all relative links in ``markdown`` for the dashboard.

    :param markdown: Handbook Markdown.
    :return: Markdown with absolute links and current code lines.
    """
    def replace(match: re.Match[str]) -> str:
        text, target = resolve_link(match.group(1), match.group(2))
        return f"[{text}]({target})"

    return _LINK.sub(replace, markdown)


def blocks(body: str) -> list[str | Image]:
    """Split a section body into Markdown runs and images.

    :param body: Section Markdown.
    :return: Markdown strings and images in document order.
    """
    result: list[str | Image] = []
    for part in re.split(r"^(!\[[^\]]*\]\([^)\s]+\))$", body, flags=re.M):
        image = _IMAGE.fullmatch(part)
        if image:
            result.append(Image(image.group(1), PACKAGE_DIR / image.group(2)))
        elif part.strip():
            result.append(part.strip())
    return result


@functools.cache
def load() -> Handbook:
    """Read and parse ``handbook.md`` once per process.

    :return: The parsed handbook.
    """
    return parse(HANDBOOK_PATH.read_text(encoding="utf-8"))
