"""Project a pair of blobs onto review rows without creating editor buffers."""

import re
import textwrap
from collections import defaultdict
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import lru_cache

from .changes import line_text
from .display import wrap_rows
from .documentation import code_page
from .languages import detect
from .review_git import load_diff


@dataclass(frozen=True, slots=True)
class Row:
    kind: str
    old: int = 0
    new: int = 0
    hunk: int = 0
    text: str = ""
    note: str = ""
    peer: int = 0
    offsets: tuple = (0, 0)
    widths: tuple = (0, 0)
    removed_to: int = 0

    def address(self, preferred):
        if self.old and (preferred == "old" or not self.new):
            return "old", self.old
        return "new", self.new


@dataclass(frozen=True)
class Layout:
    width: int
    mode: str
    context: int
    wrap: bool
    blame: bool

    @property
    def pane(self):
        return (self.width - 1) // 2 if self.mode == "split" else self.width

    @property
    def gutter(self):
        return (7 if self.mode == "split" else 13) if self.pane >= 24 else 1

    @property
    def code_width(self):
        return max(1, self.pane - self.gutter - (13 if self.blame and self.pane >= 42 else 0))


@lru_cache(maxsize=512)
def changed_words(old, new):
    if len(old) + len(new) > 4096:
        return [], []
    tokens = [list(re.finditer(r"\w+|\s+|[^\w\s]", s)) for s in (old, new)]
    left, right = ([m.group() for m in side] for side in tokens)
    matcher = SequenceMatcher(None, left, right)
    ranges = ([], [])
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag != "equal":
            for i, (start, end) in enumerate(((a, b), (c, d))):
                if end > start:
                    ranges[i].append([tokens[i][start].start(), tokens[i][end - 1].end()])
    return ranges


def load_file(root, file):
    diff = load_diff(root, file)
    pages = {}
    for side, lines, path in (("old", diff.before, file.source), ("new", diff.after, file.path)):
        language = detect(path, lines[0] if lines else "")
        if language and lines:
            pages[side] = code_page("".join(lines), language).spans
    return ReviewFile(diff, pages)


class ReviewFile:
    def __init__(self, diff, pages):
        self.diff = diff
        self.pages = pages
        self.blame = {}
        self.key = None
        self.rows = []
        self.count = len(diff.hunks())

    def lines(self, side):
        return self.diff.before if side == "old" else self.diff.after

    def cell(self, row, side, words, query):
        number = getattr(row, side)
        if not number:
            return None
        line = self.lines(side)[number - 1]
        text = line_text(line)
        spans = self.pages[side][number - 1] if side in self.pages else []
        highlights = []
        if words and row.kind != "context":
            old = row.old or (row.peer if side == "new" else 0)
            new = row.new or (row.peer if side == "old" else 0)
            if old and new:
                highlights = changed_words(line_text(self.diff.before[old - 1]), line_text(self.diff.after[new - 1]))[
                    side == "new"
                ]
        if query:
            try:
                highlights = highlights + [
                    [m.start(), m.end()] for m in query.finditer(text, timeout=0.01) if m.end() > m.start()
                ]
            except TimeoutError:
                pass
        authors = self.blame.get(side, ())
        return {
            "number": number,
            "text": text,
            "highlights": spans,
            "emphasis": highlights,
            "left": row.offsets[side == "new"],
            "width": row.widths[side == "new"],
            "no_newline": not line.endswith("\n"),
            "author": authors[number - 1] if number <= len(authors) else "",
        }

    def project(self, layout, expanded, full, notes):
        key = (
            layout,
            frozenset(expanded),
            full,
            tuple((n["id"], n["text"], n["type"], n["resolved"], n.get("replacement")) for n in notes),
        )
        if key != self.key:
            self.rows = list(self._rows(layout, expanded, full, notes))
            self.key = key
        return self.rows

    def _rows(self, layout, expanded, full, notes):
        attached = defaultdict(list)
        for note in notes:
            attached[(note["side"], note["end"])].append(note)
        for row in self._code(layout, expanded, full, attached):
            if layout.wrap and (row.old or row.new):
                yield from self._wrapped(row, layout.code_width)
            else:
                yield row
            if row.kind == "removed":
                for side, line in attached:
                    if side == "old" and row.peer <= line <= row.removed_to:
                        yield from self._comments(attached[side, line], row, layout.width)
            for side in ("old", "new"):
                line = getattr(row, side)
                if line or row.kind == "file":
                    yield from self._comments(attached.get((side, line), ()), row, layout.width)

    def _wrapped(self, row, width):
        parts = []
        for side in ("old", "new"):
            number = getattr(row, side)
            line = line_text(self.lines(side)[number - 1]) if number else ""
            parts.append([(frag.left, frag.width) for frag in wrap_rows(0, line, width, 4)])
        for i in range(max(map(len, parts))):
            left, right = (part[i] if i < len(part) else (-1, 0) for part in parts)
            yield replace(row, offsets=(left[0], right[0]), widths=(left[1], right[1]))

    @staticmethod
    def _comments(notes, row, width):
        for note in notes:
            label = f"{note['type'].upper()} · {note['author']}"
            if note["start"]:
                label += f" · {note['side']} {note['start']}"
                if note["start"] != note["end"]:
                    label += f"–{note['end']}"
            if note["resolved"]:
                label += " · resolved"
            yield Row("comment", text="╭ " + label, note=note["id"], hunk=row.hunk)
            if "replacement" in note:
                for line in note["replacement"].split("\n"):
                    for part in textwrap.wrap(line, max(1, width - 4), drop_whitespace=False) or [""]:
                        yield Row("comment", text="│ + " + part, note=note["id"], hunk=row.hunk)
                continue
            for paragraph in note["text"].split("\n"):
                for text in textwrap.wrap(paragraph, max(1, width - 4)) or [""]:
                    yield Row("comment", text="│ " + text, note=note["id"], hunk=row.hunk)

    def _context(self, a, b, c, d, context, expanded, full, attached):
        # Keep annotated lines visible even when they lie inside a large gap.
        size = b - a
        first = min(size, context) if a or c else 0
        last = max(first, size - context) if b < len(self.diff.before) or d < len(self.diff.after) else size
        if full or a in expanded:
            first = last = size
        visible = [(0, first), (last, size)]
        for side, line in attached:
            index = line - (a if side == "old" else c) - 1
            if first <= index < last:
                visible.append((max(0, index - context), min(size, index + context + 1)))
        stop = 0
        for start, end in sorted(visible):
            if start - stop > 1:
                yield Row("fold", text=f"··· {start - stop} unchanged lines ···", peer=a)
                stop = start
            for index in range(stop, end):
                yield Row("context", a + index + 1, c + index + 1, peer=a + 1 if a in expanded and not full else 0)
            stop = max(stop, end)

    def _code(self, layout, expanded, full, attached):
        yield Row("file")
        if self.diff.note:
            yield Row("notice", text=self.diff.note)
        hunk = 0
        for number, (tag, a, b, c, d) in self.diff.numbered_ops():
            if tag == "equal":
                yield from self._context(a, b, c, d, layout.context, expanded, full, attached)
                continue
            if number != hunk:
                hunk = number
                yield Row("hunk", hunk=hunk, text=f"@@ -{a + 1} +{c + 1} @@")
            if layout.mode == "split":
                for i in range(max(b - a, d - c)):
                    left = a + i + 1 if a + i < b else 0
                    right = c + i + 1 if c + i < d else 0
                    yield Row("replace" if left and right else "delete" if left else "insert", left, right, hunk)
            else:
                if layout.mode != "collapsed":
                    for i in range(b - a):
                        yield Row("delete", a + i + 1, 0, hunk, peer=c + i + 1 if c + i < d else 0)
                elif b > a:
                    yield Row(
                        "removed", hunk=hunk, peer=a + 1, removed_to=b, text=f"− {b - a} removed · Enter to reveal"
                    )
                for i in range(d - c):
                    yield Row("insert", 0, c + i + 1, hunk, peer=a + i + 1 if a + i < b else 0)
