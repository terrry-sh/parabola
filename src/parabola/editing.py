"""Text operations used by the modal editor."""

import io
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from shutil import which

OPEN_BRACKETS = {"(": ")", "[": "]", "{": "}", "<": ">"}
BRACKETS = OPEN_BRACKETS | {closing: opening for opening, closing in OPEN_BRACKETS.items()}
DOUBLE_QUOTED = r'"(?:[^"\\]|\\.)*"'
BRACKET_OR_COMMENT = r"//|[()[\]{}<>#]"
BRACKET_TOKENS = re.compile(rf"""\\.|{DOUBLE_QUOTED}|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`|{BRACKET_OR_COMMENT}""")
# A Rust lifetime starts with an apostrophe but must not hide the brackets that follow it.
RUST_BRACKET_TOKENS = re.compile(
    rf"""\\.|{DOUBLE_QUOTED}|'(?:[^'\\]|\\(?:x[0-9a-fA-F]{{2}}|u\{{[\da-fA-F_]+\}}|.))'|{BRACKET_OR_COMMENT}"""
)
AUTO_PAIRS = {key: OPEN_BRACKETS[key] for key in "([{"} | {quote: quote for quote in "'\"`"}
SUITE_KEYWORDS = {
    "if", "elif", "else", "for", "while", "def", "class", "try", "except", "finally",
    "with", "match", "case",
}
PYTHON_BRACKETS = {opening: OPEN_BRACKETS[opening] for opening in "([{"}
PYTHON_CONTEXT_LINES = 200
SUBSTITUTE = re.compile(r"(?P<scope>%|'<,'>)?s(?=$|[^a-zA-Z0-9_\s])")
VISUAL_RANGE = "'<,'>"


def leading_indent(line):
    return line[:len(line) - len(line.lstrip(" \t"))]


def python_indent(lines, width):
    """Find the indentation for a newline and for the innermost pending closer."""
    indents = [leading_indent(line) for line in lines]
    current = indents[-1]
    source = "\n".join(line[len(indent):] for line, indent in zip(lines, indents, strict=True))
    statement = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.NEWLINE and token.start[0] < len(lines):
                statement.clear()
            elif token.type not in {tokenize.COMMENT, tokenize.NEWLINE, tokenize.NL, tokenize.ENDMARKER}:
                statement.append(token)
    except tokenize.TokenError as error:
        # Incomplete parenthesized statements still yield their tokens.
        if not error.args[0].endswith("EOF in multi-line statement"):
            return current, None
    except SyntaxError:
        return current, None
    if not statement:
        return current, None
    openers = []
    for index, token in enumerate(statement):
        if token.type != tokenize.OP:
            continue
        if token.string in PYTHON_BRACKETS:
            openers.append(index)
        elif openers and PYTHON_BRACKETS[statement[openers[-1]].string] == token.string:
            openers.pop()
    if openers:
        index = openers[-1]
        row = statement[index].start[0]
        base = indents[row - 1]
        continuation = width
        if index + 1 < len(statement) and statement[index + 1].start[0] == row:
            # Align to an argument already present on the opening line.
            continuation = statement[index + 1].start[1]
        return base + " " * continuation, (PYTHON_BRACKETS[statement[index].string], base)
    base = indents[statement[0].start[0] - 1]
    first = statement[1].string if len(statement) > 1 and statement[0].string == "async" else statement[0].string
    if first in SUITE_KEYWORDS and statement[-1].string == ":":
        return base + " " * width, None
    return base, None


@dataclass(frozen=True)
class Substitute:
    scope: str
    pattern: str
    replacement: str
    flags: str


def parse_substitute(command):
    match = SUBSTITUTE.match(command)
    if match is None:
        return None
    rest = command[match.end():]
    usage = "Usage: :s/pattern/replacement/[gci]"
    if not rest or rest[0] == "\\":
        raise ValueError(usage)
    delimiter = rest[0]
    fields = []
    field = []
    # Keep escapes for the regex and replacement engines, including escaped delimiters.
    for token in re.finditer(r"\\.|.", rest[1:]):
        piece = token[0]
        if piece == delimiter and len(fields) < 2:
            fields.append("".join(field))
            field.clear()
        else:
            field.append(piece)
    fields.append("".join(field))
    if len(fields) < 2:
        raise ValueError(usage)
    pattern, replacement = fields[:2]
    flags = fields[2].strip() if len(fields) == 3 else ""
    if set(flags) - set("gci"):
        raise ValueError("Substitution flags are g (all), c (confirm), and i (ignore case)")

    def expand_token(match):
        piece = match[0]
        if piece == "&":
            return r"\g<0>"
        if piece[1] in {"&", delimiter}:
            return piece[1]
        return piece

    replacement = re.sub(r"\\.|&", expand_token, replacement)
    return Substitute(match["scope"] or "", pattern, replacement, flags)


def line_brackets(line, comment):
    pattern = RUST_BRACKET_TOKENS if comment == "//" else BRACKET_TOKENS
    for match in pattern.finditer(line):
        token = match[0]
        if token == comment:
            break
        if token in BRACKETS:
            yield match.start(), token


def bracket_positions(document, offset, direction, comment, *, include_current=False):
    row, _ = document.coordinates(offset)
    limit = document.line_count if direction > 0 else -1
    for target in range(row, limit, direction):
        start = document.line_start(target)
        matches = line_brackets(document.line(target), comment)
        if direction < 0:
            matches = reversed(list(matches))
        for column, char in matches:
            position = start + column
            if (position - offset) * direction > 0 or (include_current and position == offset):
                yield position, char


def match_bracket(document, offset, bracket, comment):
    partner = BRACKETS[bracket]
    depth = 1
    direction = 1 if bracket in OPEN_BRACKETS else -1
    for position, char in bracket_positions(document, offset, direction, comment):
        if char == bracket:
            depth += 1
        elif char == partner:
            depth -= 1
            if depth == 0:
                return position
    return None


def delimiter_bounds(document, offset, pair, comment, count=1, *, next_pair=True):
    opening, closing = pair
    row, column = document.coordinates(offset)
    line = document.line(row)
    if opening == closing:
        pattern = re.compile(r"\\.|" + re.escape(opening))
        quotes = iter(match.start() for match in pattern.finditer(line) if match[0] == opening)
        for start, end in zip(quotes, quotes):
            if start <= column <= end or (next_pair and column < start):
                base = document.line_start(row)
                return base + start, base + end
        return None

    depth = 0
    for start, char in bracket_positions(document, offset, -1, comment, include_current=True):
        if char == closing:
            depth += start < offset
        elif char == opening:
            if depth:
                depth -= 1
            else:
                count -= 1
                if count == 0:
                    end = match_bracket(document, start, opening, comment)
                    return (start, end) if end is not None and offset <= end else None
    if next_pair and count == 1:
        following = next((col for col, char in line_brackets(line, comment) if char == opening and col > column), None)
        if following is not None:
            start = document.line_start(row) + following
            end = match_bracket(document, start, opening, comment)
            if end is not None:
                return start, end
    return None


def clipboard_text(text=None):
    """Read or write the system clipboard without replacing the editor register."""
    if sys.platform == "darwin":
        command = ["pbpaste"] if text is None else ["pbcopy"]
    elif os.environ.get("WAYLAND_DISPLAY") and (tool := which("wl-paste" if text is None else "wl-copy")):
        command = [tool, "--no-newline"] if text is None else [tool]
    elif os.environ.get("DISPLAY") and (tool := which("xclip")):
        command = [tool, "-selection", "clipboard", "-out" if text is None else "-in"]
    elif os.environ.get("DISPLAY") and (tool := which("xsel")):
        command = [tool, "--clipboard", "--output" if text is None else "--input"]
    else:
        raise ValueError("No system clipboard provider found")
    try:
        result = subprocess.run(command, input=None if text is None else text.encode(),
                                stdout=subprocess.PIPE if text is None else subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, check=True, timeout=2)
        return result.stdout.decode() if text is None else None
    except (OSError, subprocess.SubprocessError, UnicodeError) as error:
        raise ValueError(f"System clipboard unavailable: {command[0]}") from error
