"""Split tree shared by the editor and its frontends."""


def replace_pane(layout, pane, replacement):
    return replace_panes(layout, {pane: replacement})


def replace_panes(layout, replacements):
    if isinstance(layout, int):
        return replacements.get(layout, layout)
    axis, first, second = layout
    first = replace_panes(first, replacements)
    second = replace_panes(second, replacements)
    if first is None or second is None:
        return second if first is None else first
    return axis, first, second


def transpose_split(layout, pane):
    """Flip the split immediately containing the pane, if any."""
    if isinstance(layout, int):
        return layout
    axis, first, second = layout
    if pane in (first, second):
        axis = "horizontal" if axis == "vertical" else "vertical"
        return axis, first, second
    return axis, transpose_split(first, pane), transpose_split(second, pane)


def regions(layout, height, width, *, gap=0, row=0, column=0):
    """Yield (pane ID, row, column, height, width); separators have no ID."""
    if isinstance(layout, int):
        yield layout, row, column, height, width
        return
    axis, first, second = layout
    if axis == "vertical":
        left = max(0, width - gap) // 2
        right = max(0, width - left - gap)
        yield from regions(first, height, left, gap=gap, row=row, column=column)
        if gap and left and right:
            yield None, row, column + left, height, gap
        yield from regions(second, height, right, gap=gap, row=row, column=column + left + gap)
    else:
        above = max(0, height - gap) // 2
        below = max(0, height - above - gap)
        yield from regions(first, above, width, gap=gap, row=row, column=column)
        if gap and above and below:
            yield None, row + above, column, gap, width
        yield from regions(second, below, width, gap=gap, row=row + above + gap, column=column)


def pane_regions(layout, height, width):
    boxes = list(regions(layout["layout"], height, width, gap=1)) if not layout["overlay"] else []
    if not boxes or any(not rows or not columns for pane, _, _, rows, columns in boxes if pane is not None):
        return [(layout["active"], 0, 0, height, width)]
    return boxes


def neighboring_pane(boxes, current, direction):
    vertical = direction in {"up", "down"}
    forward = direction in {"right", "down"}
    along, across = (0, 1) if vertical else (1, 0)
    start = boxes[current][along]
    end = start + boxes[current][along + 2]
    cross_start = boxes[current][across]
    cross_end = cross_start + boxes[current][across + 2]
    candidates = []
    for pane, rect in boxes.items():
        edge = rect[along] if forward else rect[along] + rect[along + 2]
        distance = edge - end if forward else start - edge
        other_start, other_end = rect[across], rect[across] + rect[across + 2]
        overlap = min(cross_end, other_end) - max(cross_start, other_start)
        if distance >= 0 and overlap > 0:
            center_distance = abs(cross_start + cross_end - other_start - other_end)
            candidates.append((distance, center_distance, pane))
    return min(candidates)[-1] if candidates else current
