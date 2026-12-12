"""Curses frontend; all editing goes through the editor library."""

import curses
import os
import sys
import termios
from dataclasses import dataclass

from .document import GRAPHEME, cell_width
from .terminal_styles import TerminalStyles
from .theme import HIGHLIGHT_SCOPES, load_theme

SPECIAL = {
    curses.KEY_LEFT: "<Left>",
    curses.KEY_RIGHT: "<Right>",
    curses.KEY_UP: "<Up>",
    curses.KEY_DOWN: "<Down>",
    curses.KEY_HOME: "<Home>",
    curses.KEY_END: "<End>",
    curses.KEY_BACKSPACE: "<BS>",
    curses.KEY_DC: "<Del>",
    curses.KEY_ENTER: "<CR>",
    "\x1b": "<Esc>",
    "\x08": "<BS>",
    "\x7f": "<BS>",
    "\r": "<CR>",
    "\n": "<CR>",
    "\t": "<Tab>",
    "\x0f": "<C-o>",
    "\x12": "<C-r>",
    "\x16": "<C-v>",
    "\x0c": "<C-l>",
    "\x04": "<C-d>",
    "\x05": "<C-e>",
    "\x06": "<C-f>",
    "\x0e": "<C-n>",
    "\x10": "<C-p>",
    "\x15": "<C-u>",
}


def key_event(key):
    return SPECIAL.get(key, key if isinstance(key, str) and key.isprintable() else None)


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


def add(screen, row, column, text, style=0):
    try:
        screen.addstr(row, column, text, style)
    except curses.error:
        # Curses may signal ERR after successfully filling the lower-right cell.
        pass


def draw_line(screen, row, text, left, width, styles, *scopes, fill=False, tab_width=8, spans=(),
              selection=None, block=None, carets=(), diagnostics=()):
    if fill:
        add(screen, row, 0, " " * width, styles.attr(*scopes))
    right = left + width
    eol = 0
    block_left, block_right = block if block is not None else (0, 0)
    if block_right is None:
        block_right = float("inf")
    for column, cells, glyph, offset in screen_cells(text, tab_width):
        if column >= right:
            return
        eol = column + cells
        caret = "ui.cursor.secondary" if offset in carets else None
        diagnostic = "diagnostic" if any(start <= offset < stop for start, stop in diagnostics) else None
        name = next((name for start, end, name in spans if start <= offset < end), None)
        highlight = HIGHLIGHT_SCOPES.get(name, name)
        if block is not None and text[offset] == "\t":
            for cell in range(max(column, left), min(eol, right)):
                selected = "ui.selection.primary" if block_left <= cell < block_right else None
                add(screen, row, cell - left, " ", styles.attr(*scopes, highlight, diagnostic, selected, caret))
            continue
        if column >= left and eol <= right:
            selected = selection is not None and selection[0] <= offset < selection[1]
            selected = selected or (block is not None and column < block_right and eol > block_left)
            selected_scope = "ui.selection.primary" if selected else None
            add(screen, row, column - left, glyph, styles.attr(*scopes, highlight, diagnostic, selected_scope, caret))
    selected_eol = selection is not None and selection[0] <= len(text) < selection[1]
    if block is not None and block[1] is not None:
        start, stop = max(eol, left, block_left), min(right, block_right)
        if start < stop:
            add(screen, row, start - left, " " * (stop - start), styles.attr(*scopes, "ui.selection.primary"))
            selected_eol = selected_eol or start == eol
    caret_eol = len(text) in carets
    if left <= eol < right:
        diagnostic_eol = any(start <= len(text) < stop for start, stop in diagnostics)
        if selected_eol or caret_eol or diagnostic_eol:
            selected = "ui.selection.primary" if selected_eol else None
            caret = "ui.cursor.secondary" if caret_eol else None
            diagnostic = "diagnostic" if diagnostic_eol else None
            add(screen, row, eol - left, " ", styles.attr(*scopes, diagnostic, selected, caret))


@dataclass
class Viewport:
    top: int = 0
    left: int = 0

    def follow(self, row, column, height, width):
        self.top = min(max(self.top, row - height + 1), row)
        self.left = min(max(self.left, column - width + 1), column)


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


def read_key(screen, can_cycle):
    key = screen.get_wch()
    if key != "\x1b" or not can_cycle:
        return key_event(key)
    screen.timeout(0)
    try:
        following = screen.get_wch()
    except curses.error:
        return "<Esc>"
    finally:
        screen.timeout(50)
    if following in {"n", "p"}:
        return f"<A-{following}>"
    if isinstance(following, str):
        curses.unget_wch(following)
    else:
        curses.ungetch(following)
    return "<Esc>"


def run(screen, editor):
    curses.set_escdelay(25)
    # In cbreak mode the line discipline can consume Ctrl-V and Ctrl-O.
    terminal = sys.stdin.fileno()
    settings = termios.tcgetattr(terminal)
    disabled = bytes([os.fpathconf(terminal, "PC_VDISABLE")])
    for control in (termios.VLNEXT, termios.VDISCARD):
        settings[6][control] = disabled
    termios.tcsetattr(terminal, termios.TCSANOW, settings)
    curses.def_prog_mode()
    screen.keypad(True)
    screen.timeout(50)
    theme = styles = None
    viewport = Viewport()
    viewports = {}
    buffer = None
    while not editor.closed:
        editor.poll()
        height, width = screen.getmaxyx()
        body = min(500, max(1, height - 2))
        state = editor.view(viewport.top, body)
        number = state.get("buffer")
        if number != buffer:
            viewport = viewports.setdefault(number, Viewport())
            live = {item["number"] for item in state["buffers"]}
            viewports = {key: view for key, view in viewports.items() if key in live}
            buffer = number
            state = editor.view(viewport.top, body)
        row, column = state["cursor"]
        relative_row = row - viewport.top
        cursor_line = (state["lines"][relative_row] if 0 <= relative_row < len(state["lines"])
                       else editor.view(row, 1)["lines"][0])
        tab_width = state["tab_width"]
        cells = sum(cell_count for _, cell_count, _, _ in screen_cells(cursor_line[:column], tab_width))
        old_top = viewport.top
        viewport.follow(row, cells, body, width)
        if viewport.top != old_top:
            state = editor.view(viewport.top, body)
        if styles is None or theme != state.get("theme"):
            theme = state.get("theme")
            styles = TerminalStyles(theme if theme is not None else load_theme("default"))
            screen.clear()
        selection = state.get("selection")
        diagnostic_spans = state.get("diagnostic_spans")
        carets = {}
        for caret_row, caret_column in state.get("extra_cursors", []):
            if (caret_row, caret_column) != (row, column):
                carets.setdefault(caret_row, set()).add(caret_column)
        screen.bkgdset(" ", styles.background)
        screen.erase()
        for index in range(body):
            if index < len(state["lines"]):
                spans = state["highlights"][index] if state["highlights"] else ()
                selected = selection["spans"][index] if selection is not None else None
                blockwise = selection is not None and selection.get("blockwise", False)
                draw_line(screen, index, state["lines"][index], viewport.left, width, styles,
                          tab_width=tab_width, spans=spans,
                          selection=None if blockwise else selected, block=selected if blockwise else None,
                          carets=carets.get(index + viewport.top, ()),
                          diagnostics=diagnostic_spans[index] if diagnostic_spans else ())
            else:
                add(screen, index, 0, "~", styles.attr("ui.virtual"))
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
            if any(item["dirty"] and item["number"] != buffer for item in buffers):
                buffer_label += " [+ elsewhere]"
            mode = state["mode"].replace("-", " ").upper()
            mode_scope = "select" if selection is not None else state["mode"]
            status_scope = f"ui.statusline.{mode_scope}"
            draw_line(screen, height - 2, f" {mode}{recording}{multiple}{buffer_label}  {name}{modified}  {row + 1}:{column + 1}{diagnostics}",
                      0, width, styles, status_scope, fill="bg" in styles.scope(status_scope))
        leader = state.get("leader")
        status = state["prompt"] or state["status"] or state.get("diagnostic_message", "")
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
        popup_row, popup_column = row - viewport.top, cells - viewport.left
        completion_side = None
        if state.get("completion") is not None:
            completion_side = draw_completion(screen, state["completion"], popup_row, popup_column, body, width, styles)
        documentation = state.get("documentation")
        if documentation is not None:
            draw_documentation(screen, documentation, popup_row, popup_column, body, width, completion_side, styles)
        if state["prompt"]:
            prompt_width = sum(count for _, count, _, _ in screen_cells(state["prompt"]))
            screen.move(height - 1, min(prompt_width, width - 1))
        else:
            screen.move(row - viewport.top, cells - viewport.left)
        if state.get("picker") is not None:
            screen.bkgdset(" ", styles.picker_background)
            screen.erase()
            draw_picker(screen, state["picker"], height, width, styles)
        screen.refresh()
        try:
            key = read_key(screen, documentation is not None and documentation["count"] > 1)
        except KeyboardInterrupt:
            key = "<Esc>"
        except curses.error:
            continue
        if key is not None:
            editor.feed(key)
