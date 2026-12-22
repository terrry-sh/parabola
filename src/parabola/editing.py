"""Text operations used by the modal editor."""

import io
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from itertools import chain, repeat
from shutil import which

from .block import line_width
from .document import GRAPHEME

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
FILE_REFERENCE = re.compile(r"""(?<!\w)(?:"[^"]+"|'[^']+'|`[^`]+`)|(?:\\ |[^\s"'`<>()\[\]{},;])+""")
INTEGER = re.compile(
    r"(?P<hex>0[xX][0-9a-fA-F]+(?:_[0-9a-fA-F]+)*)"
    r"|(?P<octal>0[oO][0-7]+(?:_[0-7]+)*)"
    r"|(?P<binary>0[bB][01]+(?:_[01]+)*)"
    r"|(?P<decimal>-?(?!0[xXoObB])[0-9]+(?:_[0-9]+)*)"
)
INTEGER_FORMATS = {"hex": (16, "x"), "octal": (8, "o"), "binary": (2, "b"), "decimal": (10, "d")}
REFLOW_WORD = re.compile(r"\S+")


def file_reference_at(line, column):
    return next((match[0] for match in FILE_REFERENCE.finditer(line) if match.start() <= column < match.end()), None)


def integer_edit(text, amount, *, column=0):
    """Return an edit for the first integer under or after the given column."""
    graphemes = iter(GRAPHEME.finditer(text))
    grapheme = None
    for match in INTEGER.finditer(text):
        start, end = match.span()
        if end <= column:
            continue
        while grapheme is None or grapheme.end() <= start:
            grapheme = next(graphemes)
        if grapheme.start() != start:
            continue
        while grapheme.end() < end:
            grapheme = next(graphemes)
        if grapheme.end() == end:
            break
    else:
        return None
    original = match[0]
    base, style = INTEGER_FORMATS[match.lastgroup]
    prefix = original[:2] if base != 10 else ""
    digits = original[len(prefix):].removeprefix("-")
    groups = digits.split("_")
    plain = "".join(groups)
    sign = -1 if original.startswith("-") else 1
    try:
        value = sign * int(plain, base) + amount
        if base != 10:
            value = max(0, value)
            if plain.isupper() or (prefix == "0X" and not plain.islower()):
                style = style.upper()
        padded = base != 10 or plain.startswith("0") and len(plain) > 1
        result = format(abs(value), style).zfill(len(plain) if padded else 0)
    except ValueError:
        # Python can limit conversions of very long decimal strings.
        return None
    if len(groups) > 1:
        result = _group_digits(result, groups)
    replacement = prefix + ("-" if value < 0 else "") + result
    return (start, end, replacement) if replacement != original else None


def _group_digits(digits, original):
    groups = []
    end = len(digits)
    # Preserve separator distances from the right; extend the leftmost grouping on growth.
    widths = map(len, reversed(original[1:]))
    if end > sum(map(len, original)):
        widths = chain(widths, repeat(len(original[1])))
    for width in widths:
        if end <= width:
            break
        groups.append(digits[end - width:end])
        end -= width
    groups.append(digits[:end])
    return "_".join(reversed(groups))


def leading_indent(line):
    return line[:len(line) - len(line.lstrip(" \t"))]


def reflow_edits(document, first, last, *, width, tab_width, comment_tokens=()):
    """Yield edits to the gaps between words, leaving paragraph boundaries intact."""
    previous_end = None
    previous_token = ""
    for row in range(first, last + 1):
        line = document.line(row)
        content = line.lstrip()
        indent = line[:len(line) - len(content)]
        token = next((token for token in comment_tokens if content.startswith(token)), "")
        if not content[len(token):].strip():
            previous_end = None
            continue
        # Keep code and different kinds of line comments in separate paragraphs.
        if token != previous_token:
            previous_end = None
        previous_token = token
        if previous_end is None:
            prefix = indent + (token + " " if token else "")
            prefix_width = line_width(prefix, tab_width)
            break_text = document.line_ending + prefix
        offset = document.line_start(row)
        for word in REFLOW_WORD.finditer(line, len(indent) + len(token)):
            start = offset + word.start()
            word_width = line_width(word[0], tab_width)
            if previous_end is None:
                column = line_width(line[:word.start()], tab_width) + word_width
            else:
                column += 1 + word_width
                gap = " "
                if column > width:
                    gap = break_text
                    column = prefix_width + word_width
                if document.rope.slice(previous_end, start) != gap:
                    yield previous_end, start, gap
            previous_end = offset + word.end()


def python_indent(lines, unit):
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
        continuation = unit
        if index + 1 < len(statement) and statement[index + 1].start[0] == row:
            # Align to an argument already present on the opening line.
            continuation = " " * statement[index + 1].start[1]
        return base + continuation, (PYTHON_BRACKETS[statement[index].string], base)
    base = indents[statement[0].start[0] - 1]
    first = statement[1].string if len(statement) > 1 and statement[0].string == "async" else statement[0].string
    if first in SUITE_KEYWORDS and statement[-1].string == ":":
        return base + unit, None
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


HISTORY_TIME_UNITS = {
    **dict.fromkeys(("s", "sec", "second", "seconds"), 1),
    **dict.fromkeys(("m", "min", "minute", "minutes"), 60),
    **dict.fromkeys(("h", "hr", "hour", "hours"), 3600),
    **dict.fromkeys(("d", "day", "days"), 86400),
}


def parse_history_distance(argument):
    if not argument:
        return 1, 0
    if argument.isascii() and argument.isdecimal():
        return int(argument), 0

    part = r"([0-9]+)\s*([a-z]+)\s*"
    if not re.fullmatch(f"(?:{part})+", argument):
        raise ValueError("Expected a change count or a duration such as 10s or 2m")
    seconds = 0
    seen = set()
    for count, unit in re.findall(part, argument):
        multiplier = HISTORY_TIME_UNITS.get(unit)
        if multiplier is None:
            raise ValueError(f"Unknown history time unit: {unit}")
        if multiplier in seen:
            raise ValueError(f"Repeated history time unit: {unit}")
        seen.add(multiplier)
        seconds += int(count) * multiplier
    return 0, seconds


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


def clipboard_command(*, read):
    """Select the command for one direction of clipboard access."""
    if sys.platform == "darwin":
        return ["pbpaste" if read else "pbcopy"]
    if os.environ.get("WAYLAND_DISPLAY") and (tool := which("wl-paste" if read else "wl-copy")):
        return [tool, "--no-newline"] if read else [tool]
    if os.environ.get("DISPLAY") and (tool := which("xclip")):
        return [tool, "-selection", "clipboard", "-out" if read else "-in"]
    if os.environ.get("DISPLAY") and (tool := which("xsel")):
        return [tool, "--clipboard", "--output" if read else "--input"]
    return None


def clipboard_text(text=None):
    """Read or write the system clipboard without replacing the editor register."""
    command = clipboard_command(read=text is None)
    if command is None:
        raise ValueError("No system clipboard provider found")
    try:
        result = subprocess.run(command, input=None if text is None else text.encode(),
                                stdout=subprocess.PIPE if text is None else subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, check=True, timeout=2)
        return result.stdout.decode() if text is None else None
    except (OSError, subprocess.SubprocessError, UnicodeError) as error:
        raise ValueError(f"System clipboard unavailable: {command[0]}") from error
