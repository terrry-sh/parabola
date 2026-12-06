"""Display-cell coordinates and rope-local edits for rectangular selections."""

from dataclasses import dataclass

from .document import GRAPHEME, cell_width


@dataclass(frozen=True)
class Rectangle:
    first: int
    last: int
    left: int
    right: int | None  # Exclusive; None means the end of each line.


@dataclass(frozen=True)
class BlockSlice:
    start: int
    end: int
    before: str = ""
    after: str = ""
    selected: str = ""
    cells: int = 0

    def replacement(self, text=""):
        return self.before + text + self.after


def grapheme_cells(line, tab_width):
    cell = 0
    for match in GRAPHEME.finditer(line):
        stop = cell + cell_width(match[0], cell, tab_width)
        yield match, cell, stop
        cell = stop


def cell_bounds(line, column, tab_width):
    end = 0
    for match, left, end in grapheme_cells(line, tab_width):
        if match.start() <= column < match.end():
            return left, end
    return end, end + 1


def line_width(line, tab_width):
    width = 0
    for _, _, width in grapheme_cells(line, tab_width):
        pass
    return width


def slice_cells(line, left, right, tab_width):
    """Split glyphs that cross a rectangle edge, keeping their unused cells."""
    start = end = len(line)
    before = after = ""
    selected = []
    cells = width = 0
    for match, cell, width in grapheme_cells(line, tab_width):
        if width <= left:
            continue
        if right is not None and cell >= right:
            break
        overlap = min(width, right) if right is not None else width
        overlap -= max(cell, left)
        if not selected:
            start = match.start()
            before = " " * max(left - cell, 0)
        end = match.end()
        after = " " * (width - max(cell, left) - overlap)
        cells += overlap
        selected.append(match[0] if overlap == width - cell else " " * overlap)
    if not selected and right is not None and width < left:
        selected.append(" " * (right - left))
    return BlockSlice(start, end, before, after, "".join(selected), cells)


def insertion_at(line, column, tab_width, *, pad):
    """Resolve an insertion boundary, splitting a tab but preserving a wide glyph."""
    width = 0
    for match, left, width in grapheme_cells(line, tab_width):
        if column == left:
            return BlockSlice(match.start(), match.start())
        if column < width:
            before = " " * (column - left)
            if match[0] == "\t":
                return BlockSlice(match.start(), match.end(), before, " " * (width - column))
            return BlockSlice(match.start(), match.start(), before)
    if column > width and not pad:
        return None
    return BlockSlice(len(line), len(line), " " * max(column - width, 0))
