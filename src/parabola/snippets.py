"""Expand LSP snippet text and keep its placeholder ranges in order."""

import re
from dataclasses import dataclass
from time import monotonic

import regex

NAME = re.compile(r"[0-9]+|[A-Za-z_][A-Za-z_0-9]*")
CAPTURE = re.compile(r"[0-9]+")
MAX_DEPTH = 64
MAX_EXPANSION = 1024 * 1024
TRANSFORM_TIMEOUT = 0.05
CASE_MODIFIERS = {"upcase", "downcase", "capitalize", "camelcase", "pascalcase", "snakecase", "kebabcase"}
CASE_WORDS = regex.compile(r"[\p{L}0-9]+")
CASE_BOUNDARY = regex.compile(r"(?<=\p{Ll})(?=\p{Lu})|(?<=\p{Lu})(?=\p{Lu}\p{Ll})")


def change_case(value, modifier):
    if modifier == "upcase":
        return value.upper()
    if modifier == "downcase":
        return value.lower()
    if modifier == "capitalize":
        return value[:1].upper() + value[1:]
    if modifier == "snakecase":
        value = regex.sub(r"(\p{Ll})(\p{Lu})", r"\1_\2", value)
        return re.sub(r"[\s-]+", "_", value).lower()
    words = CASE_WORDS.findall(value)
    if not words:
        return value
    if modifier == "kebabcase":
        return "-".join(part.lower() for word in words for part in CASE_BOUNDARY.split(word))
    first = words[0][:1].lower() + words[0][1:] if modifier == "camelcase" else ""
    remaining = words[1:] if modifier == "camelcase" else words
    return first + "".join(word[:1].upper() + word[1:] for word in remaining)


@dataclass(frozen=True)
class CaptureFormat:
    number: int
    modifier: str | None = None
    if_value: str | None = None
    else_value: str | None = None

    def render(self, match):
        value = ""
        if match is not None and self.number <= match.re.groups:
            value = match[self.number] or ""
        if self.modifier is not None:
            return change_case(value, self.modifier)
        branch = self.if_value if value else self.else_value
        return value if branch is None else branch


@dataclass(frozen=True)
class Transform:
    pattern: regex.Pattern
    parts: tuple[str | CaptureFormat, ...]
    replace_all: bool

    @classmethod
    def compile(cls, pattern, parts, options):
        if set(options) - set("dgimsuy") or len(set(options)) != len(options):
            raise ValueError(f"Invalid snippet regex options: {options}")
        flags = regex.VERSION0
        for option, flag in (("i", regex.I), ("m", regex.M), ("s", regex.S)):
            if option in options:
                flags |= flag
        if "y" in options:
            pattern = rf"\G(?:{pattern})"
        try:
            compiled = regex.compile(pattern, flags)
        except (regex.error, OverflowError, RecursionError) as error:
            raise ValueError(f"Invalid snippet regex: {error}") from error
        return cls(compiled, parts, "g" in options)

    def replacement(self, match):
        for part in self.parts:
            yield part if isinstance(part, str) else part.render(match)

    def apply(self, value, *, deadline=None):
        pieces = []
        offset = length = 0
        matched = False
        now = monotonic()
        deadline = min(deadline, now + TRANSFORM_TIMEOUT) if deadline is not None else now + TRANSFORM_TIMEOUT
        if deadline <= now:
            return value

        def append(text):
            nonlocal length
            length += len(text)
            if length > MAX_EXPANSION or monotonic() > deadline:
                raise TimeoutError
            pieces.append(text)

        try:
            for match in self.pattern.finditer(value, timeout=deadline - now):
                matched = True
                append(value[offset:match.start()])
                for part in self.replacement(match):
                    append(part)
                offset = match.end()
                if not self.replace_all:
                    break
            if matched:
                append(value[offset:])
            elif any(isinstance(part, CaptureFormat) and part.else_value for part in self.parts):
                for part in self.replacement(None):
                    append(part)
            else:
                return value
        except TimeoutError:
            # Server-supplied regexes must not stall editing or grow without bound.
            return value
        return "".join(pieces)


@dataclass(frozen=True)
class Field:
    name: int | str
    default: tuple | None = None
    transform: Transform | None = None


class Parser:
    def __init__(self, text):
        self.text = text
        self.index = 0

    def parts(self, depth=0):
        if depth > MAX_DEPTH:
            raise ValueError("Snippet placeholders are nested too deeply")
        parts, literal = [], []
        text = self.text
        while self.index < len(text):
            char = text[self.index]
            if char == "}" and depth:
                break
            self.index += 1
            if char == "\\" and self.index < len(text) and text[self.index] in "\\$}":
                literal.append(text[self.index])
                self.index += 1
            elif char == "$" and (field := self.field(depth)) is not None:
                if literal:
                    parts.append("".join(literal))
                    literal.clear()
                parts.append(field)
            else:
                literal.append(char)
        if literal:
            parts.append("".join(literal))
        return tuple(parts)

    def field(self, depth):
        text = self.text
        braced = text.startswith("{", self.index)
        match = NAME.match(text, self.index + braced)
        if match is None:
            return None
        name = int(match[0]) if match[0].isascii() and match[0].isdigit() else match[0]
        self.index = match.end()
        if not braced:
            return Field(name)
        if text.startswith("/", self.index):
            self.index += 1
            return Field(name, transform=self.transform())
        if text.startswith("|", self.index) and isinstance(name, int):
            self.index += 1
            return Field(name, (self.choice(),))
        default = None
        if text.startswith(":", self.index):
            self.index += 1
            default = self.parts(depth + 1)
        if not text.startswith("}", self.index):
            raise ValueError("Unclosed snippet placeholder")
        self.index += 1
        return Field(name, default)

    def choice(self):
        first = []
        collecting = True
        while self.index < len(self.text):
            char = self.text[self.index]
            self.index += 1
            if char == "\\" and self.index < len(self.text) and self.text[self.index] in "\\,|":
                char = self.text[self.index]
                self.index += 1
            elif char == ",":
                collecting = False
                continue
            elif char == "|" and self.text.startswith("}", self.index):
                self.index += 1
                return "".join(first)
            if collecting:
                first.append(char)
        raise ValueError("Unclosed snippet choice")

    def transform(self):
        pattern, _ = self.until("/", "/")
        literal, parts = [], []
        while self.index < len(self.text):
            char = self.text[self.index]
            self.index += 1
            if char == "/":
                if literal:
                    parts.append("".join(literal))
                options, _ = self.until("}", "")
                return Transform.compile(pattern, tuple(parts), options)
            if char == "\\" and self.index < len(self.text) and self.text[self.index] in "\\/$}":
                literal.append(self.text[self.index])
                self.index += 1
            elif char == "$" and (capture := self.capture_format()) is not None:
                if literal:
                    parts.append("".join(literal))
                    literal.clear()
                parts.append(capture)
            else:
                literal.append(char)
        raise ValueError("Unclosed snippet transformation")

    def capture_format(self):
        braced = self.text.startswith("{", self.index)
        match = CAPTURE.match(self.text, self.index + braced)
        if match is None:
            return None
        number = int(match[0])
        self.index = match.end()
        if not braced:
            return CaptureFormat(number)
        if self.text.startswith("}", self.index):
            self.index += 1
            return CaptureFormat(number)
        if not self.text.startswith(":", self.index):
            raise ValueError("Invalid snippet capture format")
        self.index += 1
        operator = self.text[self.index:self.index + 1]
        if operator in {"/", "+", "?", "-"}:
            self.index += 1
        if operator == "/":
            modifier, _ = self.until("}", "")
            if modifier not in CASE_MODIFIERS:
                raise ValueError(f"Unknown snippet case modifier: {modifier}")
            return CaptureFormat(number, modifier=modifier)
        if operator == "+":
            value, _ = self.until("}", "\\/$}")
            return CaptureFormat(number, if_value=value)
        if operator == "?":
            if_value, delimiter = self.until(":}", r"\/$:}")
            if delimiter != ":":
                raise ValueError("Snippet conditional format needs an else branch")
            else_value, _ = self.until("}", "\\/$}")
            return CaptureFormat(number, if_value=if_value, else_value=else_value)
        value, _ = self.until("}", "\\/$}")
        return CaptureFormat(number, else_value=value)

    def until(self, delimiters, escapes):
        chars = []
        while self.index < len(self.text):
            char = self.text[self.index]
            self.index += 1
            if char in delimiters:
                return "".join(chars), char
            if char == "\\" and self.index < len(self.text):
                following = self.text[self.index]
                self.index += 1
                chars.append(following if following in escapes else char + following)
            else:
                chars.append(char)
        raise ValueError("Unclosed snippet transformation")


@dataclass(eq=False)
class Tabstop:
    number: int
    start: int
    end: int
    parent: "Tabstop | None" = None
    preferred: bool = True
    transform: Transform | None = None

    def ancestors(self):
        parent = self.parent
        while parent is not None:
            yield parent
            parent = parent.parent

    def shift(self, delta):
        self.start += delta
        self.end += delta


def snippet_fields(parts):
    for part in parts:
        if isinstance(part, Field):
            yield part
            if part.default is not None:
                yield from snippet_fields(part.default)


def expand_snippet(source, variables):
    parts = Parser(source).parts()
    definitions = {}
    numbers = {}
    next_number = 0
    for field in snippet_fields(parts):
        if isinstance(field.name, int):
            next_number = max(next_number, field.name)
            if field.default is not None:
                definitions.setdefault(field.name, field)
    tabs = []
    flattened = {}
    deadline = monotonic() + TRANSFORM_TIMEOUT

    def emit(text, length, value):
        length += len(value)
        if length > MAX_EXPANSION:
            raise ValueError("Expanded snippet is too large")
        text.append(value)
        return length

    def render(nodes, text, length=0, *, parent=None, collect=True, visiting=()):
        nonlocal next_number
        for node in nodes:
            if isinstance(node, str):
                length = emit(text, length, node)
                continue
            number = node.name
            if isinstance(number, str):
                if node.transform is not None:
                    value = node.transform.apply(variables.get(number, ""), deadline=deadline)
                    length = emit(text, length, value)
                    continue
                if number in variables:
                    length = emit(text, length, variables[number])
                    continue
                if node.default is not None:
                    length = render(node.default, text, length, parent=parent, collect=collect, visiting=visiting)
                    continue
                if number not in numbers:
                    next_number += 1
                    numbers[number] = next_number
                value, number = number, numbers[number]
                definition = node
                default = (value,)
            else:
                definition = definitions.get(number, node)
                default = definition.default or ()
            if number in visiting or len(visiting) >= MAX_DEPTH:
                raise ValueError("Recursive snippet placeholder")
            children_visiting = (*visiting, number)
            stop = None
            if collect:
                stop = Tabstop(number, length, length, parent, definition is node, node.transform)
                tabs.append(stop)
            if collect and definition is node and node.transform is None:
                length = render(default, text, length, parent=stop, visiting=children_visiting)
            else:
                if number not in flattened:
                    pieces = []
                    render(default, pieces, collect=False, visiting=children_visiting)
                    flattened[number] = "".join(pieces)
                value = flattened[number]
                if node.transform is not None:
                    value = node.transform.apply(value, deadline=deadline)
                length = emit(text, length, value)
            if stop is not None:
                stop.end = length
        return length

    text = []
    render(parts, text)
    return "".join(text), tabs


def update_tabstops(tabs, field, start, end, inserted):
    """Rebase ranges after a change within field, keeping touching stops distinct."""
    delta = inserted - (end - start)
    ancestors = set(field.ancestors())
    removed = set()
    after_field = False
    replace_field = start == field.start and end == field.end
    for tab in tabs:
        if tab is field:
            tab.end += delta
            after_field = True
        elif tab in ancestors:
            tab.end += delta
        elif after_field:
            if tab.parent in removed:
                removed.add(tab)
            elif field in tab.ancestors():
                if replace_field or (start < tab.end and end > tab.start):
                    removed.add(tab)
                elif tab.start >= end:
                    tab.shift(delta)
            else:
                tab.shift(delta)
    if removed:
        tabs[:] = [tab for tab in tabs if tab not in removed]
