"""Display cells and soft-wrap geometry shared by editing and rendering."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import chain
from typing import NamedTuple

from .block import line_width
from .document import GRAPHEME, cell_width


def gutter_layout(display, line_count, has_diff, width):
    """Return visible columns and their widths, reserving at least one text cell."""
    layout = display.get("gutters", ("diff",) if has_diff else ())
    columns = []
    remaining = width - 1
    for kind in layout:
        size = len(str(line_count)) if kind == "line-numbers" else 1
        if size <= remaining:
            columns.append((kind, size))
            remaining -= size
    return columns


def gutter_width(columns):
    return sum(size for _, size in columns)


def screen_cells(text, tab_width=8):
    column = 0
    for match in GRAPHEME.finditer(text):
        grapheme = match[0]
        width = cell_width(grapheme, column, tab_width)
        if grapheme == "\t":
            glyph = " " * width
        elif any(ord(character) < 32 or 127 <= ord(character) < 160 for character in grapheme):
            glyph = "�"
        else:
            glyph = grapheme
        yield column, width, glyph, match.start()
        column += width


class DisplayCell(NamedTuple):
    column: int
    width: int
    glyph: str
    offset: int | None
    document_column: int
    scope: str | None = None


def display_cells(text, tab_width, hints):
    extra_width = document_end = 0
    pending = iter(hints)
    hint = next(pending, None)
    # The last entry lets end-of-line hints share the same placement logic.
    for column, width, glyph, offset in chain(screen_cells(text, tab_width), [(None, 0, "", len(text))]):
        if column is None:
            column = document_end
        while hint is not None and hint[0] <= offset:
            _, label, kind = hint
            scope = "ui.virtual.inlay-hint" + (f".{kind}" if kind else "")
            for _, label_width, label_glyph, _ in screen_cells(label, tab_width):
                yield DisplayCell(column + extra_width, label_width, label_glyph, None, column, scope)
                extra_width += label_width
            hint = next(pending, None)
        if width:
            yield DisplayCell(column + extra_width, width, glyph, offset, column)
        document_end = column + width


def screen_column(text, offset, tab_width, hints=()):
    if not hints:
        return line_width(text[:offset], tab_width)
    end = 0
    for cell in display_cells(text, tab_width, hints):
        if cell.offset is not None and cell.offset >= offset:
            return cell.column
        end = cell.column + cell.width
    return end


@dataclass(frozen=True)
class DisplayRow:
    line: int
    left: int
    width: int
    cells: list[DisplayCell] | None = None
    continuation: int = 0
    finish_line: bool = True

    def cursor_offset(self, column, *, eol=None):
        """Find a caret position on this row, or None for a virtual-only row."""
        target = self.left + column
        offset = None
        for cell in self.cells:
            # A split tab is only editable where it starts. Inlay hints have no source offset.
            if cell.column < self.left or cell.offset is None:
                continue
            if cell.column > target:
                return cell.offset if offset is None else offset
            offset = cell.offset
        if self.finish_line and eol is not None:
            end = self.cells[-1].column + self.cells[-1].width if self.cells else self.left
            if end < self.left + self.width and (offset is None or end <= target):
                return eol
        return offset


def wrap_rows(line, text, width, tab_width, *, cursor_at_end=False, hints=()):
    cells = list(display_cells(text, tab_width, hints))
    starts = [cell.column for cell in cells]
    edges = [0]
    breaks = []
    for column, size, glyph, offset, _, _ in cells:
        end = column + size
        if offset is not None and text[offset] == "\t":
            edges.extend(range(column + 1, end))
        edges.append(end)
        if (glyph == " " if offset is None else text[offset] in " \t"):
            breaks.append(end)
    left = 0
    length = edges[-1]
    continuation = 0
    while length - left > width:
        limit = left + width
        right = edges[bisect_right(edges, limit) - 1]
        if right == left:
            right = limit  # A glyph may be wider than a one-column terminal.
        word_break = bisect_right(breaks, right)
        if word_break:
            boundary = breaks[word_break - 1]
            if left < boundary and limit - boundary <= min(20, width // 4):
                right = boundary
        first = max(0, bisect_right(starts, left) - 1)
        last = bisect_left(starts, right)
        yield DisplayRow(line, left, right - left, cells[first:last], continuation, finish_line=False)
        continuation += 1
        left = right
    first = max(0, bisect_right(starts, left) - 1)
    extra_row = cursor_at_end and length - left == width
    yield DisplayRow(line, left, width, cells[first:], continuation, finish_line=not extra_row)
    if extra_row:
        yield DisplayRow(line, length, width, [], continuation + 1)
