"""Render documentation and local inspection popups into terminal text and style spans."""

from dataclasses import dataclass, field

from ._rope import markdown_blocks
from .document import Document, character_column
from .languages import LANGUAGES, Highlighting

LANGUAGE_ALIASES = {"py": "python", "py3": "python", "python3": "python", "rs": "rust",
                    "yml": "yaml", "md": "markdown", "js": "javascript", "ts": "typescript",
                    "sh": "bash", "shell": "bash", "rb": "ruby", "c++": "cpp"}


@dataclass
class HelpPage:
    lines: list[str] = field(default_factory=list)
    spans: list[list] = field(default_factory=list)
    active: tuple[int, int] | None = None
    server: str = ""

    def append(self, other):
        if not other.lines:
            return
        if self.lines:
            self.lines.append("")
            self.spans.append([])
        self.lines.extend(other.lines)
        self.spans.extend(other.spans)


@dataclass
class Documentation:
    kind: str
    context: tuple[Document, int, int, str]
    deadline: float | None
    pages: list[HelpPage] = field(default_factory=list)
    selected: int = 0
    preferred: int = 0
    scroll: int = 0

    def scroll_key(self, key):
        if key not in {"<C-u>", "<C-d>"} or not self.pages:
            return False
        step = -4 if key == "<C-u>" else 4
        self.scroll = min(max(0, self.scroll + step), len(self.pages[self.selected].lines) - 1)
        return True

    def view(self):
        if not self.pages:
            return None
        page = self.pages[self.selected]
        return {
            "kind": self.kind, "lines": page.lines, "spans": page.spans,
            "active": page.active, "scroll": self.scroll, "server": page.server,
            "selected": self.selected, "count": len(self.pages),
        }


def code_page(text, language):
    if not text:
        return HelpPage()
    lines = text.replace("\r\n", "\n").split("\n")
    language = LANGUAGE_ALIASES.get(language, language)
    if language in LANGUAGES:
        spans = Highlighting(language).visible(Document("\n".join(lines)), 0, len(lines))
    else:
        spans = [[[0, len(line), "code"]] if line else [] for line in lines]
    return HelpPage(lines, spans)


def append_prose(page, row):
    line, spans = "", []
    for text, style in row:
        start = len(line)
        line += text
        if style:
            spans.append([start, len(line), style])
    # Give long paragraphs scrollable rows even when CommonMark folds soft breaks.
    start = 0
    while len(line) - start > 72:
        stop = line.rfind(" ", start + 1, start + 73)
        if stop < 0:
            stop = start + 72
        page.lines.append(line[start:stop])
        page.spans.append([[max(left, start) - start, min(right, stop) - start, style]
                           for left, right, style in spans if left < stop and start < right])
        start = stop
        while start < len(line) and line[start] == " ":
            start += 1
    page.lines.append(line[start:])
    page.spans.append([[max(left, start) - start, right - start, style]
                       for left, right, style in spans if start < right])


def documentation_page(contents):
    page = HelpPage()
    if isinstance(contents, list):
        for section in contents:
            page.append(documentation_page(section))
        return page
    if isinstance(contents, dict):
        value = contents.get("value")
        if not isinstance(value, str):
            return page
        if contents.get("kind") == "plaintext":
            lines = value.strip().splitlines()
            return HelpPage(lines, [[] for _ in lines])
        if isinstance(contents.get("language"), str):
            return code_page(value, contents["language"].lower())
        contents = value
    if not isinstance(contents, str):
        return page
    for language, block in markdown_blocks(contents):
        if language is not None:
            page.append(code_page("\n".join("".join(text for text, _ in row) for row in block), language))
            continue
        fragment = HelpPage()
        for row in block:
            append_prose(fragment, row)
        page.append(fragment)
    return page


def signature_page(signature, preferred_parameter, language):
    label = signature["label"]
    page = code_page(label, language)
    parameters = signature.get("parameters") or []
    index = signature.get("activeParameter")
    if index is None:
        index = preferred_parameter
    if type(index) is int and 0 <= index < len(parameters):
        parameter = parameters[index]["label"]
        if isinstance(parameter, str):
            start = label.find(parameter, label.find("(") + 1)
            if start >= 0:
                page.active = start, start + len(parameter)
        elif isinstance(parameter, list) and len(parameter) == 2:
            try:
                start, end = (character_column(label, column, "utf-16") for column in parameter)
                if start < end:
                    page.active = start, end
            except (ValueError, TypeError):
                pass
    page.append(documentation_page(signature.get("documentation")))
    if page.active is not None and "\r\n" in label:
        start, end = page.active
        page.active = len(label[:start].replace("\r\n", "\n")), len(label[:end].replace("\r\n", "\n"))
    return page
