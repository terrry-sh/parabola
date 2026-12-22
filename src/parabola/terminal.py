"""Curses frontend; all editing goes through the editor library."""

import curses
import sys
from collections import deque
from dataclasses import dataclass
from functools import partial

from .block import cell_bounds, line_width
from .display import DisplayRow, display_cells, screen_cells, screen_column, wrap_rows
from .input import MAX_PASTE_CHARS, Paste
from .terminal_styles import TerminalStyles
from .theme import HIGHLIGHT_SCOPES, highlight_scope_at, load_theme
from .windows import pane_regions

SPECIAL = {
    **{chr(code): f"<C-{chr(96 + code)}>" for code in range(1, 27)},
    **{curses.KEY_F0 + number: f"<F{number}>" for number in range(1, 13)},
    curses.KEY_LEFT: "<Left>",
    curses.KEY_RIGHT: "<Right>",
    curses.KEY_UP: "<Up>",
    curses.KEY_DOWN: "<Down>",
    curses.KEY_HOME: "<Home>",
    curses.KEY_END: "<End>",
    curses.KEY_BACKSPACE: "<BS>",
    curses.KEY_DC: "<Del>",
    curses.KEY_ENTER: "<CR>",
    curses.KEY_BTAB: "<S-Tab>",
    "\x1b": "<Esc>",
    "\x03": "<Esc>",
    "\x08": "<BS>",
    "\x7f": "<BS>",
    "\r": "<CR>",
    "\n": "<CR>",
    "\t": "<Tab>",
}


def key_event(key):
    return SPECIAL.get(key, key if isinstance(key, str) and key.isprintable() else None)


def add(screen, row, column, text, style=0):
    try:
        screen.addstr(row, column, text, style)
    except curses.error:
        # Curses may signal ERR after successfully filling the lower-right cell.
        pass


def draw_line(screen, row, text, left, width, styles, *scopes, fill=False, tab_width=8, spans=(),
              selection=None, block=None, marked=(), carets=(), diagnostics=(), origin=0, cells=None,
              hints=(), finish_line=True, labels=None):
    if fill:
        add(screen, row, origin, " " * width, styles.attr(*scopes))
    right = left + width
    eol = left if cells is not None else 0
    block_left, block_right = block if block is not None else (0, 0)
    if block_right is None:
        block_right = float("inf")
    for column, size, glyph, offset, document_column, scope in (
        display_cells(text, tab_width, hints) if cells is None else cells
    ):
        if column >= right:
            return
        eol = column + size
        if offset is None:
            if column >= left and eol <= right:
                add(screen, row, origin + column - left, glyph, styles.attr(*scopes, scope))
            continue
        caret = "ui.cursor.secondary" if offset in carets else None
        diagnostic = "diagnostic" if any(start <= offset < stop for start, stop in diagnostics) else None
        highlight = highlight_scope_at(spans, offset)
        marked_scope = "ui.selection" if any(start <= offset < stop for start, stop in marked) else None
        if text[offset] == "\t" and (block is not None or column < left or eol > right):
            for cell in range(max(column, left), min(eol, right)):
                selected = selection is not None and selection[0] <= offset < selection[1]
                source_cell = document_column + cell - column
                selected_scope = ("ui.selection.primary" if selected or block_left <= source_cell < block_right
                                  else marked_scope)
                add(screen, row, origin + cell - left, " ",
                    styles.attr(*scopes, highlight, diagnostic, selected_scope, caret))
            continue
        if column >= left and eol <= right:
            if labels and (label := labels.get(offset)) is not None:
                style = styles.attr(*scopes, "ui.menu", "ui.menu.selected")
                add(screen, row, origin + column - left, label.ljust(size), style)
                continue
            selected = selection is not None and selection[0] <= offset < selection[1]
            selected = selected or (block is not None and document_column < block_right
                                    and document_column + size > block_left)
            selected_scope = "ui.selection.primary" if selected else marked_scope
            add(screen, row, origin + column - left, glyph,
                styles.attr(*scopes, highlight, diagnostic, selected_scope, caret))
    if not finish_line:
        return
    selected_eol = selection is not None and selection[0] <= len(text) < selection[1]
    if block is not None and block[1] is not None:
        shift = eol - line_width(text, tab_width)
        start, stop = max(eol, left, block_left + shift), min(right, block_right + shift)
        if start < stop:
            add(screen, row, origin + start - left, " " * (stop - start), styles.attr(*scopes, "ui.selection.primary"))
            selected_eol = selected_eol or start == eol
    caret_eol = len(text) in carets
    if left <= eol < right:
        diagnostic_eol = any(start <= len(text) < stop for start, stop in diagnostics)
        marked_eol = any(start <= len(text) < stop for start, stop in marked)
        if selected_eol or marked_eol or caret_eol or diagnostic_eol:
            selected = "ui.selection.primary" if selected_eol else "ui.selection" if marked_eol else None
            caret = "ui.cursor.secondary" if caret_eol else None
            diagnostic = "diagnostic" if diagnostic_eol else None
            add(screen, row, origin + eol - left, " ", styles.attr(*scopes, diagnostic, selected, caret))


@dataclass
class Viewport:
    top: int = 0
    left: int = 0
    wrap_skip: int = 0
    alignment_sequence: int = 0
    cursor_row: int = 0

    def follow(self, row, column, height, width):
        self.top = min(max(self.top, row - height + 1), row)
        self.left = min(max(self.left, column - width + 1), column)
        self.wrap_skip = 0


def wrapped_layout(state, top, width, cursor):
    row, column = cursor
    line = row - top
    text = state["lines"][line]
    tab_width = state["tab_width"]
    hints = state.get("inlay_hints", [])
    column_cell = screen_column(text, column, tab_width, hints[line] if hints else ())
    gutter = int(bool(state.get("git_marks") and width > 1))
    rows = []
    cursor_row = 0
    for index, text in enumerate(state["lines"]):
        for fragment in wrap_rows(index, text, width - gutter, tab_width,
                                  cursor_at_end=index == line and column == len(text),
                                  hints=hints[index] if hints else ()):
            if index == line and fragment.left <= column_cell:
                cursor_row = len(rows)
            rows.append(fragment)
    return rows, cursor_row, min(width - 1, gutter + column_cell - rows[cursor_row].left)


def wrapped_view(read_view, state, viewport, height, width):
    viewport.left = 0
    while True:
        row = state["cursor"][0]
        top = min(max(viewport.top, row - height + 1), row)
        if viewport.top != top:
            viewport.top, viewport.wrap_skip = top, 0
            state = read_view(top, height)
            continue
        rows, cursor_row, cursor_column = wrapped_layout(state, viewport.top, width, state["cursor"])
        first = min(max(viewport.wrap_skip, cursor_row - height + 1), cursor_row)
        first_row = rows[first]
        viewport.wrap_skip = first_row.continuation
        if not first_row.line:
            return state, rows[first:first + height], cursor_row - first, cursor_column
        viewport.top += first_row.line
        state = read_view(viewport.top, height)


def viewport_line(read_view, state, top, row):
    index = row - top
    if not 0 <= index < len(state["lines"]):
        state, index = read_view(row, 1), 0
    hints = state.get("inlay_hints", [])
    return state["lines"][index], state["tab_width"], hints[index] if hints else ()


def align_viewport(read_view, state, viewport, height, width):
    alignment = state.get("viewport_alignment")
    if alignment is None or alignment["sequence"] == viewport.alignment_sequence:
        return state
    viewport.alignment_sequence = alignment["sequence"]
    previous_top = viewport.top
    anchor = alignment["cursor"]
    placement = alignment["placement"]
    if placement == "horizontal-center":
        if not state.get("soft_wrap"):
            row, offset = anchor
            text, tab_width, hints = viewport_line(read_view, state, previous_top, row)
            text_width = width - int(bool(state.get("git_marks") and width > 1))
            column = screen_column(text, offset, tab_width, hints)
            center = text_width // 2
            if text[offset:offset + 1] != "\t":
                start, end = cell_bounds(text, offset, tab_width)
                center = min(center, max(0, text_width - (end - start)))
            viewport.left = max(0, column - center)
        return state
    if isinstance(placement, int):
        screen_row = min(placement, height - 1)
    else:
        screen_row = {
            "top": 0, "center": (height - 1) // 2, "bottom": height - 1, "keep-row": min(viewport.cursor_row, height - 1),
        }[placement]
    top = max(0, anchor[0] - screen_row)
    viewport.wrap_skip = 0
    if state.get("soft_wrap"):
        # Each preceding document line contributes at least one screen row.
        # Start far enough back, then choose the exact rendered fragment.
        probe = state if top == previous_top else read_view(top, height)
        rows, anchor_row, _ = wrapped_layout(probe, top, width, anchor)
        first = rows[max(0, anchor_row - screen_row)]
        top += first.line
        viewport.wrap_skip = first.continuation
    viewport.top = top
    return state if top == previous_top else read_view(top, height)


def document_view(read_view, state, viewport, body, width):
    state = align_viewport(read_view, state, viewport, body, width)
    if state.get("soft_wrap"):
        state, fragments, row, column = wrapped_view(read_view, state, viewport, body, width)
        viewport.cursor_row = row
        return state, fragments, row, column
    row, column = state["cursor"]
    text, tab_width, hints = viewport_line(read_view, state, viewport.top, row)
    cells = screen_column(text, column, tab_width, hints)
    old_top = viewport.top
    gutter = int(bool(state.get("git_marks") and width > 1))
    viewport.follow(row, cells, body, width - gutter)
    if viewport.top != old_top:
        state = read_view(viewport.top, body)
        if int(bool(state.get("git_marks") and width > 1)) != gutter:
            gutter = 1 - gutter
            viewport.follow(row, cells, body, width - gutter)
    viewport.cursor_row = row - viewport.top
    return state, None, viewport.cursor_row, gutter + cells - viewport.left


DIFF_MARKS = {"insert": "+", "replace": "~", "delete": "−", "fold": "·"}


def draw_document(screen, state, viewport, body, width, styles, wrapped=None):
    row, column = state["cursor"]
    selection = state.get("selection")
    marked = state.get("marked_selections", [])
    hints = state.get("inlay_hints", [])
    labels = state.get("word_jump_labels", [])
    diagnostics = state.get("diagnostic_spans")
    marks = state.get("git_marks", [])
    gutter = int(bool(marks and width > 1))
    carets = {}
    for caret_row, caret_column in state.get("extra_cursors", []):
        if (caret_row, caret_column) != (row, column):
            carets.setdefault(caret_row, set()).add(caret_column)
    rows = wrapped if wrapped is not None else [
        DisplayRow(index, viewport.left, width - gutter) for index in range(min(body, len(state["lines"])))
    ]
    for screen_row, fragment in enumerate(rows):
        index = fragment.line
        if gutter and marks[index] and not fragment.continuation:
            kind = marks[index]
            add(screen, screen_row, 0, DIFF_MARKS[kind], styles.attr(f"diff.{kind}"))
        spans = state["highlights"][index] if state["highlights"] else ()
        selected = selection["spans"][index] if selection is not None else None
        blockwise = selection is not None and selection.get("blockwise", False)
        draw_line(screen, screen_row, state["lines"][index], fragment.left, fragment.width, styles,
                  tab_width=state["tab_width"], spans=spans,
                  selection=None if blockwise else selected, block=selected if blockwise else None,
                  marked=marked[index] if marked else (),
                  carets=carets.get(index + viewport.top, ()),
                  diagnostics=diagnostics[index] if diagnostics else (), origin=gutter, cells=fragment.cells,
                  hints=hints[index] if hints else (), finish_line=fragment.finish_line,
                  labels=dict(labels[index]) if labels else None)
    for screen_row in range(len(rows), body):
        add(screen, screen_row, gutter, "~", styles.attr("ui.virtual"))


def changes_layout(width, active):
    sidebar = min(34, max(1, width // 3)) if width >= (62 if active else 5) else 0
    pane = sidebar + 1 if sidebar else 0
    return sidebar, pane, int(width - pane > 1)


def draw_changes(screen, changes, viewport, body, width, tab_width, column, styles):
    active = changes["focus"] == "editor"
    sidebar, pane, gutter = changes_layout(width, active)
    origin = pane + gutter
    if sidebar:
        title = "Staged · HEAD → index" if changes["staged"] else "Changes · HEAD"
        draw_line(screen, 0, title, 0, sidebar, styles, "ui.picker.prompt")
        for index in range(body):
            add(screen, index, sidebar, "│", styles.attr("ui.virtual"))
        for index, label in enumerate(changes["labels"][:body - 1]):
            scope = "ui.picker.selected" if index == changes["selected"] else None
            draw_line(screen, index + 1, label, 0, sidebar, styles, "ui.picker", scope,
                      fill=scope is not None)
    for index, item in enumerate(changes["rows"]):
        kind, text = item["kind"], item["text"]
        scope = f"diff.{kind}" if kind in DIFF_MARKS else None
        if scope is not None and gutter:
            add(screen, index, pane, DIFF_MARKS[kind], styles.attr(scope))
        left = viewport.left if active and kind != "fold" else 0
        carets = item.get("carets", ())
        if index == changes["cursor_row"]:
            carets = [caret for caret in carets if caret != column]
        hints = item.get("inlay_hints", ())
        draw_line(screen, index, text, left, width - origin, styles, scope,
                   tab_width=tab_width, spans=item.get("highlights", ()), selection=item.get("selection"),
                   block=item.get("block"), marked=item.get("marked_selections", ()), carets=carets,
                   diagnostics=item.get("diagnostics", ()), origin=origin, hints=hints)
        if item.get("no_newline"):
            end = screen_column(text, len(text), tab_width, hints)
            if left <= end + 1 < left + width - origin:
                add(screen, index, origin + end + 1 - left, "⏎", styles.attr("ui.virtual"))
    if not changes["rows"]:
        draw_line(screen, 0, changes["note"], 0, width - origin, styles, "ui.virtual", origin=origin)


def draw_picker(screen, picker, height, width, styles):
    prompt = f"{picker['title']}: {picker['query']}"
    cells = sum(count for _, count, _, _ in screen_cells(prompt))
    left = max(0, cells - width + 1)
    draw_line(screen, 0, prompt, left, width, styles, "ui.picker", "ui.picker.prompt")
    limit = max(1, height - 1)
    row = 1
    for index, label in enumerate(picker["labels"][:max(0, limit - row)]):
        scope = "ui.picker.selected" if index == picker["selected"] else None
        draw_line(screen, row, label, 0, width, styles, "ui.picker", scope, fill="bg" in styles.scope(scope))
        row += 1
    if picker["preview"] and row < limit:
        draw_line(screen, row, "── Preview ──", 0, width, styles, "ui.picker", "ui.picker.preview.label")
        row += 1
    for index, text in enumerate(picker["preview"][:max(0, limit - row)]):
        scope = "ui.picker.preview.current" if index == picker["preview_row"] else "ui.picker.preview"
        draw_line(screen, row + index, text, 0, width, styles, "ui.picker", scope)
    if height > 1:
        draw_line(screen, height - 1, picker["hint"], 0, width, styles, "ui.picker", "ui.picker.hint")
    screen.move(0, min(cells, width - 1))


def key_label(key):
    return "Space" if key == " " else key


def draw_completion(screen, popup, row, column, body, width, styles):
    labels = popup["labels"]
    below = body - row - 1
    count = min(6, len(labels), max(row, below))
    if count <= 0:
        return
    selected = popup["selected"]
    start = max(0, selected - count + 1) if selected is not None else 0
    visible = labels[start:start + count]
    menu_width = min(width, 2 + max(sum(cells for _, cells, _, _ in screen_cells(label)) for label in visible))
    x = min(max(0, column), width - menu_width)
    side = "below" if count <= below else "above"
    y = row + 1 if side == "below" else row - count
    for index, label in enumerate(visible, start):
        scope = "ui.menu.selected" if index == selected else "ui.menu.item"
        style = styles.attr("ui.menu", scope)
        add(screen, y, x, " " * menu_width, style)
        for cell, size, glyph, _ in screen_cells(label):
            if cell + size >= menu_width:
                break
            add(screen, y, x + cell + 1, glyph, style)
        y += 1
    return side


def draw_documentation(screen, popup, row, column, body, width, completion_side, styles):
    above, below = row, body - row - 1
    signature = popup["kind"] == "signature"
    side = "above" if signature or above > below else "below"
    if completion_side is not None:
        side = "above" if completion_side == "below" else "below"
    elif (above if side == "above" else below) < 2:
        side = "below" if side == "above" else "above"
    room = min(10, above if side == "above" else below)
    if room <= 0:
        return
    title = ""
    if popup["count"] > 1:
        title = f"{popup['selected'] + 1}/{popup['count']}  {popup['server']}  Alt-P/Alt-N".strip()
    content_width = max((sum(size for _, size, _, _ in screen_cells(line)) for line in popup["lines"]), default=0)
    menu_width = min(72, width, 1 + max(content_width, len(title)))
    left = min(max(0, column), width - menu_width)
    rows = []
    offset = 0
    for index, line in enumerate(popup["lines"]):
        if index >= popup["scroll"]:
            cells = []
            right = 0
            for cell, size, glyph, char in screen_cells(line):
                if cell + size - right >= menu_width:
                    rows.append(cells)
                    if len(rows) == room:
                        break
                    cells = []
                    right = cell
                strong = popup["active"] and popup["active"][0] <= offset + char < popup["active"][1]
                name = next((name for start, end, name in popup["spans"][index] if start <= char < end), None)
                active = "ui.popup.info.active" if strong else None
                style = styles.attr("ui.popup", "ui.popup.info", HIGHLIGHT_SCOPES.get(name, name), active)
                cells.append((cell - right, glyph, style))
            rows.append(cells)
        offset += len(line) + 1
        if len(rows) >= room:
            break
    if title and room > 1:
        style = styles.attr("ui.popup", "ui.popup.info", "ui.popup.info.title")
        rows.insert(0, [(index, char, style) for index, char in enumerate(title[:menu_width])])
    rows = rows[:room]
    top = row - len(rows) if side == "above" else row + 1
    for index, cells in enumerate(rows, top):
        add(screen, index, left, " " * menu_width, styles.attr("ui.popup", "ui.popup.info"))
        for cell, glyph, style in cells:
            add(screen, index, left + cell, glyph, style)


PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"


class TerminalInput:
    def __init__(self, screen):
        self.screen = screen
        self.payload = None
        self.tail = deque(maxlen=len(PASTE_END))

    def read(self, can_cycle):
        if self.payload is not None:
            return self._read_paste()
        key = self.screen.get_wch()
        if key != "\x1b":
            return key_event(key)
        following = []
        self.screen.timeout(25)
        try:
            for expected in PASTE_START[1:]:
                char = self.screen.get_wch()
                following.append(char)
                if char != expected:
                    break
            else:
                self.payload = []
                self.tail.clear()
                self.screen.keypad(False)
        except curses.error:
            pass
        finally:
            self.screen.timeout(50)
        if self.payload is not None:
            return self._read_paste()
        if can_cycle and len(following) == 1 and following[0] in {"n", "p"}:
            return f"<A-{following[0]}>"
        for char in reversed(following):
            if isinstance(char, str):
                curses.unget_wch(char)
            else:
                curses.ungetch(char)
        return "<Esc>"

    def _read_paste(self):
        limit = MAX_PASTE_CHARS + len(PASTE_END)
        while True:
            char = self.screen.get_wch()
            if not isinstance(char, str):
                continue
            self.tail.append(char)
            if len(self.payload) <= limit:
                self.payload.append(char)
            if char == "~" and "".join(self.tail) == PASTE_END:
                payload, self.payload = self.payload, None
                self.screen.keypad(True)
                if len(payload) <= limit:
                    return Paste("".join(payload[:-len(PASTE_END)]))
                return Paste("".join(payload[:MAX_PASTE_CHARS + 1]))


def run(screen, editor):
    # Raw input keeps the terminal line discipline from consuming pasted control bytes.
    curses.raw()
    curses.nonl()
    sys.stdout.write("\x1b[?2004h")
    sys.stdout.flush()
    try:
        _run(screen, editor)
    finally:
        sys.stdout.write("\x1b[?2004l")
        sys.stdout.flush()


def _run(screen, editor):
    curses.set_escdelay(25)
    screen.keypad(True)
    screen.timeout(50)
    keys = TerminalInput(screen)
    theme = styles = None
    viewports = {}
    diff_viewports = {}
    while not editor.closed:
        editor.poll()
        height, width = screen.getmaxyx()
        body = min(500, max(1, height - 2))
        layout = editor.pane_layout()
        active = layout["active"]
        buffers_by_pane = dict(layout["panes"])
        boxes = pane_regions(layout, body, width)
        _, y, x, rows, columns = next(box for box in boxes if box[0] == active)
        buffer = buffers_by_pane[active]
        viewport = viewports.setdefault((active, buffer), Viewport())
        diff_viewport = diff_viewports.setdefault((active, buffer), Viewport())
        state = editor.view(viewport.top, rows, diff_viewport.top)
        live_buffers = {item["number"] for item in state["buffers"]}
        for views in (viewports, diff_viewports):
            for key in tuple(views):
                if key[0] not in buffers_by_pane or key[1] not in live_buffers:
                    del views[key]
        row, column = state["cursor"]
        tab_width = state["tab_width"]
        changes = state.get("changes")
        wrapped = None
        if changes is None:
            popup_row = popup_column = 0
            if state.get("picker") is None:
                state, wrapped, popup_row, popup_column = document_view(editor.view, state, viewport, rows, columns)
                popup_row += y
                popup_column += x
        elif changes["focus"] == "editor":
            popup_row = changes["cursor_row"]
            item = changes["rows"][popup_row]
            cells = screen_column(item["text"], column, tab_width, item.get("inlay_hints", ()))
            _, pane, gutter = changes_layout(width, True)
            origin = pane + gutter
            diff_viewport.follow(changes["top"] + popup_row, cells, body, width - origin)
            diff_viewport.top = changes["top"]
            popup_column = origin + cells - diff_viewport.left
        else:
            popup_row, popup_column = min(body - 1, (changes["selected"] or 0) + 1), 0
        if styles is None or theme != state.get("theme"):
            theme = state.get("theme")
            styles = TerminalStyles(theme if theme is not None else load_theme("default"))
            screen.clear()
        selection = state.get("selection")
        screen.bkgdset(" ", styles.background)
        screen.erase()
        if changes is not None:
            draw_changes(screen, changes, diff_viewport, body, width, tab_width, column, styles)
        elif state.get("picker") is None:
            for pane, y, x, rows, columns in boxes:
                if pane is None:
                    for index in range(rows):
                        border = "│" if columns == 1 else "─" * columns
                        add(screen, y + index, x, border, styles.attr("ui.virtual"))
                    continue
                if pane == active:
                    pane_state, pane_view, fragments = state, viewport, wrapped
                else:
                    pane_view = viewports.setdefault((pane, buffers_by_pane[pane]), Viewport())
                    read_view = partial(editor.view_pane, pane)
                    pane_state, fragments, _, _ = document_view(
                        read_view, read_view(pane_view.top, rows), pane_view, rows, columns,
                    )
                window = screen if len(boxes) == 1 else screen.derwin(rows, columns, y, x)
                draw_document(window, pane_state, pane_view, rows, columns, styles, wrapped=fragments)
        if height > 1:
            name = state["path"] or "[No Name]"
            modified = " [+]" if state["dirty"] else ""
            diagnostics = f"  {state['diagnostics']} diagnostics" if state["diagnostics"] else ""
            recording = f" recording @{state['recording']}" if state.get("recording") else ""
            multiple = "  MULTI" if state.get("cursor_count") else ""
            if multiple and state.get("follow"):
                multiple += " FOLLOW"
            buffers = state.get("buffers", [])
            buffer_label = f" b{buffer}" if len(buffers) > 1 else ""
            if len(buffers_by_pane) > 1:
                buffer_label += f" [window {active}]"
            if any(item["dirty"] and item["number"] != buffer for item in buffers):
                buffer_label += " [+ elsewhere]"
            mode = state["mode"].replace("-", " ").upper()
            if changes is not None:
                if changes["focus"] == "list":
                    mode = "STAGED" if changes["staged"] else "CHANGES"
                    name = changes["path"]
                    modified = ""
                    diagnostics = ""
                else:
                    mode += " · DIFF"
                    name = changes["path"] or name
            mode_scope = "select" if selection is not None else state["mode"]
            status_scope = f"ui.statusline.{mode_scope}"
            location = "" if changes is not None and changes["focus"] == "list" else f"  {row + 1}:{column + 1}"
            draw_line(screen, height - 2, f" {mode}{recording}{multiple}{buffer_label}  {name}{modified}{location}{diagnostics}",
                      0, width, styles, status_scope, fill="bg" in styles.scope(status_scope))
        leader = state.get("leader")
        status = state["prompt"] or state["status"] or state.get("diagnostic_message", "")
        showing_editor = changes is None or changes["focus"] == "editor"
        if not status and changes is not None:
            if showing_editor:
                note = changes["note"]
                hint = "F3 files  F4 staged  [c / ]c hunks"
                status = f"{note}  ·  {hint}" if note and note != "No text changes" else hint
            else:
                action = "Tab working" if changes["staged"] else "Enter edit  Tab staged"
                status = f"j/k files  {action}  Ctrl-U/D scroll  Esc close"
        if leader is None:
            options = [f"{index}. {choice}" for index, choice in enumerate(state["choices"], 1)]
        else:
            options = [f" {key_label(key)}  {title}" for key, title in leader["bindings"]]
            status = f"{key_label(leader['key'])} leader  Esc cancel"
        options = options[:max(0, body - 1)]
        for option_row, option in enumerate(options, body - len(options)):
            draw_line(screen, option_row, option, 0, width, styles, "ui.menu", fill=True)
        command_scope = "ui.command.prompt" if state["prompt"] else "ui.command.status"
        draw_line(screen, height - 1, status, 0, width, styles, command_scope)
        completion_side = None
        if showing_editor and state.get("completion") is not None:
            completion_side = draw_completion(screen, state["completion"], popup_row, popup_column, body, width, styles)
        documentation = state.get("documentation") if showing_editor else None
        if documentation is not None:
            draw_documentation(screen, documentation, popup_row, popup_column, body, width, completion_side, styles)
        if state["prompt"]:
            prompt_width = sum(count for _, count, _, _ in screen_cells(state["prompt"]))
            screen.move(height - 1, min(prompt_width, width - 1))
        else:
            screen.move(popup_row, popup_column)
        if state.get("picker") is not None:
            screen.bkgdset(" ", styles.picker_background)
            screen.erase()
            draw_picker(screen, state["picker"], height, width, styles)
        screen.refresh()
        try:
            key = keys.read(documentation is not None and documentation["count"] > 1)
        except KeyboardInterrupt:
            key = "<Esc>"
        except curses.error:
            continue
        if isinstance(key, Paste):
            editor.paste(key.text)
        elif key is not None:
            cursor_row = viewport.cursor_row if changes is None and state.get("picker") is None else None
            editor.feed(key, viewport_size=(body, width), viewport_cursor_row=cursor_row, viewport_left=viewport.left)
