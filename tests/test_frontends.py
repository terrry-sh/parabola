import errno
import fcntl
import os
import pty
import select
import socket
import stat
import struct
import subprocess
import sys
import termios
from functools import partial
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from parabola.changes import Diff
from parabola.config import Config
from parabola.display import wrap_rows
from parabola.document import Document
from parabola.editor import Editor
from parabola.rpc import RemoteEditor
from parabola.terminal import (
    Viewport,
    document_view,
    draw_document,
    draw_statusline,
    wrapped_view,
)
from parabola.windows import pane_regions


def eventually(check, timeout=8):
    end = monotonic() + timeout
    while monotonic() < end:
        result = check()
        if result:
            return result
        sleep(0.02)
    raise AssertionError("timed out waiting for editor")


def test_soft_wrap_handles_wide_glyphs_and_follows_an_insert_cursor():
    assert [(row.left, row.width) for row in wrap_rows(0, "abc界xxx", 4, 8)] == [(0, 3), (3, 4), (7, 4)]
    editor = Editor(Document("abcdefghijklmnop\nnext\nlast"))
    try:
        editor.execute("wrap")
        assert editor.view(0, 2)["soft_wrap"]
        editor.feed("A")
        viewport = Viewport()
        _, rows, screen_row, screen_column = wrapped_view(editor.view, editor.view(0, 2), viewport, 2, 4)
        assert [(row.line, row.left) for row in rows] == [(0, 12), (0, 16)]
        assert (screen_row, screen_column) == (1, 0)
        assert editor.document.coordinates(editor.cursor) == (0, 16)
        editor.feed("<Esc>")
        editor.feed("j")
        _, rows, screen_row, screen_column = wrapped_view(editor.view, editor.view(viewport.top, 2), viewport, 2, 4)
        assert [(row.line, row.left) for row in rows] == [(0, 12), (1, 0)]
        assert (screen_row, screen_column) == (1, 3)
    finally:
        editor.close()


def test_word_jump_renders_labels_on_visible_wrapped_rows():
    editor = Editor(Document("界語 alpha beta\nhidden"))
    try:
        editor.execute("wrap")
        editor.cursor = 3
        viewport = Viewport()
        for key in "gW":
            editor.feed(key, viewport_size=(2, 6), viewport_cursor_row=1)
        state, rows, row, column = document_view(editor.view, editor.view(0, 2), viewport, 2, 6)
        assert (row, column) == (1, 0)
        assert state["word_jump_labels"] == [[[3, "a"], [4, "a"], [0, "a"], [1, "b"]], []]

        rendered = []
        screen = SimpleNamespace(addstr=lambda *args: rendered.append(args))
        styles = SimpleNamespace(attr=lambda *scopes: scopes)
        draw_document(screen, state, viewport, 2, 6, styles, wrapped=rows)
        assert [(y, x, glyph) for y, x, glyph, scope in rendered if "ui.menu.selected" in scope] == [
            (0, 0, "a "), (0, 2, "b "), (1, 0, "a"), (1, 1, "a"),
        ]
        for key in "ab":
            editor.feed(key)
        assert editor.view(0, 2)["cursor"] == [0, 0]
    finally:
        editor.close()


def test_wrapped_motions_preserve_screen_column_across_tabs_and_short_rows():
    editor = Editor(Document("abc界\tdefghijk\r\nx\r\n0123456789\r\nlast"))
    try:
        editor.execute("wrap")

        def move(keys, position, screen_position):
            for key in keys:
                editor.feed(key, viewport_size=(8, 5))
            state = editor.view(0, 8)
            assert tuple(state["cursor"]) == position
            assert wrapped_view(editor.view, state, Viewport(), 8, 5)[2:] == screen_position

        move("2l", (0, 2), (0, 2))
        move("gj", (0, 4), (1, 0))  # The desired cell is inside the tab.
        move("gj", (0, 9), (2, 2))  # Moving off the tab restores the desired column.
        move("3gj", (2, 2), (5, 2))  # Pass a short final fragment and a short line.
        move("4gk", (0, 4), (1, 0))
        move("2lgk", (0, 3), (0, 3))  # Target the second cell of 界 and land at its start.
        move("j", (1, 0), (4, 0))
        move("j", (2, 3), (5, 3))
        move("2k", (0, 3), (0, 3))
        editor.execute("nowrap")
        for key in "gj":
            editor.feed(key, viewport_size=(8, 5))
        assert editor.view(0, 8)["cursor"] == [1, 0]
    finally:
        editor.close()


def test_wrapped_motions_skip_tab_continuations_and_support_visual_and_operators():
    editor = Editor(Document("\tXYZ\nABC\n\nlast"))
    try:
        editor.execute("wrap")

        def feed(keys):
            for key in keys:
                editor.feed(key, viewport_size=(8, 3))

        feed("gj")
        assert editor.view(0, 1)["cursor"] == [0, 1]  # The second screen row is all tab continuation.
        feed("gk")
        assert editor.view(0, 1)["cursor"] == [0, 0]
        feed("ygj")
        assert editor.register.text == "\t"
        assert not editor.register.linewise
        feed("vgj")
        assert editor.view(0, 1)["selection"]["spans"] == [[0, 2]]
        editor.feed("<Esc>")
        feed("3gj")
        assert editor.view(0, 4)["cursor"] == [2, 0]  # An empty document line is a valid stop.
        feed("0ygk")
        assert editor.register.text == "ABC\n"
        assert editor.register.linewise
        assert editor.view(0, 4)["cursor"] == [1, 0]
    finally:
        editor.close()


def test_wrapped_motions_follow_git_gutter_and_inlay_hint_geometry(monkeypatch):
    editor = Editor(Document("abcdefghijk\nlast"))
    try:
        diff = Diff(["before\n", "last"], ["abcdefghijk\n", "last"], True)
        monkeypatch.setattr(editor, "_gutter_diff", lambda buffer: diff)
        hints = [[(2, "界界界界", "type")], []]
        monkeypatch.setattr(editor, "_view_inlay_hints", lambda buffer, top, end: hints[top:end])
        editor.execute("wrap")

        for keys, cursor, screen_position in [
            ("l", [0, 1], (0, 2)),
            ("gj", [0, 2], (2, 3)),  # Skip a row containing only hints.
            ("gj", [0, 6], (3, 2)),  # Restore the desired screen column.
            ("2gk", [0, 1], (0, 2)),
        ]:
            for key in keys:
                editor.feed(key, viewport_size=(8, 6))
            state = editor.view(0, 8)
            assert state["cursor"] == cursor
            assert wrapped_view(editor.view, state, Viewport(), 8, 6)[2:] == screen_position
    finally:
        editor.close()


def test_split_viewports_follow_their_own_cursors():
    editor = Editor(Document("abcdefghijk\n" * 10 + "last row"))
    left, right = Viewport(), Viewport()
    try:
        editor.execute("vsplit")
        for key in "9j$":
            editor.feed(key)
        _, _, row, column = document_view(editor.view, editor.view(0, 3), right, 3, 5)
        assert (right.top, right.left, row, column) == (7, 6, 2, 4)
        read_left = partial(editor.view_pane, 1)
        _, _, row, column = document_view(read_left, read_left(0, 3), left, 3, 5)
        assert (left.top, left.left, row, column) == (0, 0, 0, 0)
    finally:
        editor.close()


def test_horizontal_centering_uses_display_cells_and_only_moves_the_active_split(monkeypatch):
    text = "abcdefghi\t界XYZ"
    editor = Editor(Document("\n".join([text] * 12)))
    viewports = {1: Viewport(), 2: Viewport()}
    size = (4, 18)  # The active right pane is nine cells wide, including the Git gutter.
    try:
        diff = Diff(["before\n"], [text + "\n"] * 12, True)
        monkeypatch.setattr(editor, "_gutter_diff", lambda buffer: diff)
        hints = [[] for _ in range(12)]
        hints[4] = [(10, "p: ", "parameter")]
        monkeypatch.setattr(editor, "_view_inlay_hints", lambda buffer, top, end: hints[top:end])
        editor.execute("vsplit")

        def draw(pane):
            height, width = next(box[3:] for box in pane_regions(editor.pane_layout(), *size) if box[0] == pane)
            viewport = viewports[pane]
            view = partial(editor.view_pane, pane)
            state, fragments, row, column = document_view(view, view(viewport.top, height), viewport, height, width)
            return state, fragments, row, column, height, width

        for key in "4j9lvl":
            editor.feed(key)
        selection = editor.view(0, 6)["selection"]
        left_state, _, left_row, left_column, _, _ = draw(1)
        _, _, row, column, _, _ = draw(2)
        assert (row, column, viewports[2].top, viewports[2].left) == (3, 8, 1, 12)

        for key in "2zm":
            editor.feed(key)
        state, rows, row, column, height, width = draw(2)
        assert state["cursor"] == [4, 10]
        assert editor.view(0, 6)["selection"] == selection
        assert (row, column, viewports[2].top, viewports[2].left) == (3, 5, 1, 15)
        rendered = []
        screen = SimpleNamespace(addstr=lambda *args: rendered.append(args))
        styles = SimpleNamespace(attr=lambda *scopes: scopes)
        draw_document(screen, state, viewports[2], height, width, styles, wrapped=rows)
        assert any((y, x, glyph) == (row, column, "界") for y, x, glyph, _ in rendered)

        for key in "hzm":
            editor.feed(key)
        state, _, row, column, _, _ = draw(2)
        assert state["cursor"] == [4, 9]  # The cursor is on the tab itself.
        assert (row, column, viewports[2].top, viewports[2].left) == (3, 5, 1, 5)
        state, _, row, column, _, _ = draw(1)
        assert (state["cursor"], row, column, viewports[1].top, viewports[1].left) == (
            left_state["cursor"], left_row, left_column, 0, 0,
        )

        editor.execute("wrap")
        before, _, row, column, _, _ = draw(2)
        for key in "zm":
            editor.feed(key)
        state, _, after_row, after_column, _, _ = draw(2)
        assert state["viewport_alignment"] == before["viewport_alignment"]
        assert (state["cursor"], after_row, after_column, viewports[2].left) == (before["cursor"], row, column, 0)
    finally:
        editor.close()


def test_horizontal_centering_keeps_a_wide_character_visible_in_two_cells():
    editor = Editor(Document("abcd界"))
    viewport = Viewport()
    try:
        for key in "$zm":
            editor.feed(key)
        state, _, row, column = document_view(editor.view, editor.view(0, 1), viewport, 1, 2)
        assert state["cursor"] == [0, 4]
        assert (viewport.left, row, column) == (4, 0, 0)
    finally:
        editor.close()


def test_viewport_alignment_places_wrapped_cursor_row_in_active_split_only():
    editor = Editor(Document("\n".join(["abcdefghij" * 5] * 12)))
    viewports = {1: Viewport(), 2: Viewport()}
    size = (8, 22)  # Ten cells in the left pane and eleven in the right.
    try:
        editor.execute("wrap")
        editor.execute("vsplit")

        def feed(keys):
            for key in keys:
                editor.feed(key, viewport_size=size)

        def draw(pane):
            _, _, _, height, width = next(box for box in pane_regions(editor.pane_layout(), *size) if box[0] == pane)
            viewport = viewports[pane]
            view = partial(editor.view_pane, pane)
            state, rows, row, column = document_view(view, view(viewport.top, height), viewport, height, width)
            return state["cursor"], (row, column), (viewport.top, rows[0].left)

        feed("5j36lzt")
        assert draw(2) == ([5, 36], (0, 3), (5, 33))
        assert draw(1) == ([0, 0], (0, 0), (0, 0))
        feed("gk")
        assert draw(2) == ([5, 25], (0, 3), (5, 22))
        feed("gj")
        assert draw(2) == ([5, 36], (1, 3), (5, 22))  # The earlier alignment request is consumed.
        feed("zz")
        assert draw(2) == ([5, 36], (3, 3), (5, 0))
        feed("zb")
        assert draw(2) == ([5, 36], (7, 3), (4, 11))
        assert draw(1) == ([0, 0], (0, 0), (0, 0))

        feed(["<C-w>", "h", *"5j36lzb"])
        assert draw(1) == ([5, 36], (7, 6), (4, 10))
        assert draw(2) == ([5, 36], (7, 3), (4, 11))
        feed(["<C-w>", "l", *"vlzt"])
        assert editor.view(0, 8)["selection"]["anchor"] == [5, 36]
        assert draw(2) == ([5, 37], (0, 4), (5, 33))
        assert draw(1) == ([5, 36], (7, 6), (4, 10))
    finally:
        editor.close()


def test_single_row_scrolling_keeps_the_wrapped_cursor_visible_in_its_split():
    editor = Editor(Document("\n".join(["abc界\tdefghijklmn"] * 8)))
    viewports = {1: Viewport(), 2: Viewport()}
    size = (4, 11)
    try:
        def feed(keys):
            for key in keys:
                viewport = viewports[editor.pane_layout()["active"]]
                editor.feed(key, viewport_size=size, viewport_cursor_row=viewport.cursor_row)

        def draw(pane):
            height, width = next(box[3:] for box in pane_regions(editor.pane_layout(), *size) if box[0] == pane)
            viewport = viewports[pane]
            view = partial(editor.view_pane, pane)
            state, rows, row, column = document_view(view, view(viewport.top, height), viewport, height, width)
            return state["cursor"], (row, column), (viewport.top, rows[0].left)

        editor.execute("wrap")
        feed("9l")
        editor.execute("vsplit")
        initial = ([0, 9], (2, 2), (0, 0))
        assert draw(1) == draw(2) == initial
        for expected in [
            ([0, 9], (1, 2), (0, 5)),
            ([0, 9], (0, 2), (0, 10)),
            ([0, 14], (0, 2), (0, 15)),  # The cursor advances only when it would leave the viewport.
            ([1, 2], (0, 2), (1, 0)),
        ]:
            feed("zj")
            assert draw(2) == expected
            assert draw(1) == initial

        feed("zk")
        assert draw(2) == ([1, 2], (1, 2), (0, 15))
        feed("9zk")
        assert draw(2) == ([0, 14], (3, 2), (0, 0))  # Clamp the viewport before moving the cursor.
        feed("zk")
        assert draw(2) == ([0, 14], (3, 2), (0, 0))

        feed("v2zj")
        assert draw(2) == ([0, 14], (1, 2), (0, 10))
        feed("3zj")
        assert draw(2) == ([1, 4], (0, 0), (1, 5))
        selection = editor.view(0, 3)["selection"]
        assert selection["anchor"] == [0, 14]
        assert selection["spans"] == [[14, 17], [0, 5], None]
        assert draw(1) == initial
    finally:
        editor.close()


def test_single_row_scrolling_counts_split_tab_continuations():
    editor = Editor(Document("\tXYZ\nABC"))
    viewport = Viewport()
    try:
        editor.execute("wrap")
        editor.feed("l")
        state, rows, row, _ = document_view(editor.view, editor.view(0, 3), viewport, 3, 3)
        assert (state["cursor"], rows[0].left, row) == ([0, 1], 0, 2)
        for key in "zj":
            editor.feed(key, viewport_size=(3, 3), viewport_cursor_row=viewport.cursor_row)
        state, rows, row, _ = document_view(editor.view, editor.view(0, 3), viewport, 3, 3)
        assert (state["cursor"], rows[0].left, row) == ([0, 1], 3, 1)
    finally:
        editor.close()


def test_viewport_motions_land_on_visible_continuations_in_the_active_split():
    editor = Editor(Document("\n".join(["abc界\tdefghijklmn"] * 8)))
    viewports = {1: Viewport(), 2: Viewport()}
    size = (5, 11)
    try:
        def feed(keys):
            for key in keys:
                viewport = viewports[editor.pane_layout()["active"]]
                editor.feed(key, viewport_size=size, viewport_cursor_row=viewport.cursor_row)

        def draw(pane):
            height, width = next(box[3:] for box in pane_regions(editor.pane_layout(), *size) if box[0] == pane)
            viewport = viewports[pane]
            view = partial(editor.view_pane, pane)
            state, rows, row, column = document_view(view, view(viewport.top, height), viewport, height, width)
            return state["cursor"], (row, column), (viewport.top, rows[0].left)

        editor.execute("wrap")
        editor.execute("vsplit")
        feed("2j9l")
        assert draw(2) == ([2, 9], (4, 2), (1, 10))
        for keys, cursor, screen_position in [
            ("H", [1, 7], (0, 0)),
            ("M", [2, 0], (2, 0)),
            ("L", [2, 7], (4, 0)),
            ("2H", [1, 12], (1, 0)),
            ("2L", [2, 5], (3, 3)),  # First nonblank character after the tab.
        ]:
            feed(keys)
            assert draw(2) == (cursor, screen_position, (1, 10))
            assert draw(1) == ([0, 0], (0, 0), (0, 0))

        feed("vH")
        assert draw(2) == ([1, 7], (0, 0), (1, 10))
        selection = editor.view(0, 4)["selection"]
        assert selection["anchor"] == [2, 5]
        assert selection["spans"] == [None, [7, 17], [0, 6], None]
        feed("L")
        assert draw(2) == ([2, 7], (4, 0), (1, 10))
        selection = editor.view(0, 4)["selection"]
        assert selection["anchor"] == [2, 5]
        assert selection["spans"] == [None, None, [5, 8], None]
    finally:
        editor.close()


def test_viewport_motions_skip_tab_continuations_and_stop_inside_the_pane():
    editor = Editor(Document("\t界XYZ\nshort"))
    viewport = Viewport()
    try:
        editor.execute("wrap")
        editor.feed("l")
        document_view(editor.view, editor.view(0, 3), viewport, 3, 3)
        for key in "zj":
            editor.feed(key, viewport_size=(3, 3), viewport_cursor_row=viewport.cursor_row)
        state, rows, row, column = document_view(editor.view, editor.view(0, 3), viewport, 3, 3)
        assert (state["cursor"], rows[0].left, row, column) == ([0, 1], 6, 1, 0)
        for key, cursor, screen_row in [("H", [0, 1], 1), ("L", [0, 3], 2), ("M", [0, 1], 1)]:
            editor.feed(key, viewport_size=(3, 3), viewport_cursor_row=viewport.cursor_row)
            state, rows, row, column = document_view(editor.view, editor.view(0, 3), viewport, 3, 3)
            assert (state["cursor"], rows[0].left, row, column) == (cursor, 6, screen_row, 0)
    finally:
        editor.close()


def test_viewport_motions_ignore_empty_screen_rows_below_eof():
    editor = Editor(Document("  alpha\n\tbravo\n charlie"))
    viewport = Viewport()
    try:
        document_view(editor.view, editor.view(0, 8), viewport, 8, 20)
        for key, cursor in [("M", [1, 1]), ("L", [2, 1]), ("H", [0, 2])]:
            editor.feed(key, viewport_size=(8, 20), viewport_cursor_row=viewport.cursor_row)
            state, _, row, _ = document_view(editor.view, editor.view(0, 8), viewport, 8, 20)
            assert state["cursor"] == cursor
            assert (viewport.top, row) == (0, cursor[0])
    finally:
        editor.close()


def test_viewport_alignment_accepts_line_count_without_changing_column():
    editor = Editor(Document("\n".join(["abcdefghij"] * 12)))
    viewport = Viewport()
    try:
        for key in "7l8zz":
            editor.feed(key)
        assert editor.view(0, 10)["cursor"] == [7, 7]
        state, _, row, column = document_view(editor.view, editor.view(0, 6), viewport, 6, 5)
        assert (viewport.top, row, column) == (5, 2, 4)
        assert state["cursor"] == [7, 7]
        editor.feed("<C-o>")
        assert editor.view(0, 10)["cursor"] == [0, 7]
        for key in "zb":
            editor.feed(key)
        _, _, row, column = document_view(editor.view, editor.view(viewport.top, 6), viewport, 6, 5)
        assert (viewport.top, row, column) == (0, 0, 4)
    finally:
        editor.close()


def test_page_motions_use_each_split_height_and_extend_wrapped_visual_ranges():
    editor = Editor(Document("\n".join(["abc界\tdefghijklmn"] * 12)))
    viewports = {1: Viewport(), 2: Viewport()}
    size = (12, 5)  # Five rows above and six below the separator.
    try:
        def feed(*keys):
            for key in keys:
                editor.feed(key, viewport_size=size)

        def draw(pane):
            height, width = next(box[3:] for box in pane_regions(editor.pane_layout(), *size) if box[0] == pane)
            viewport = viewports[pane]
            view = partial(editor.view_pane, pane)
            state, rows, row, column = document_view(view, view(viewport.top, height), viewport, height, width)
            return state["cursor"], (row, column), (viewport.top, rows[0].left)

        editor.execute("wrap")
        feed(*"9l", "<C-w>", "s")
        assert draw(1) == draw(2) == ([0, 9], (2, 2), (0, 0))
        feed("<C-f>")
        assert draw(2) == ([2, 2], (2, 2), (1, 10))
        assert draw(1) == ([0, 9], (2, 2), (0, 0))
        feed("<C-b>")
        assert draw(2) == ([0, 9], (2, 2), (0, 0))

        feed("v", "2", "<C-f>")
        assert draw(2) == ([3, 9], (2, 2), (3, 0))
        selection = editor.view(0, 5)["selection"]
        assert selection["anchor"] == [0, 9]
        assert selection["spans"] == [[9, 17], [0, 17], [0, 17], [0, 10], None]
        feed("<C-b>")
        assert draw(2) == ([2, 2], (2, 2), (1, 10))
        selection = editor.view(0, 5)["selection"]
        assert selection["anchor"] == [0, 9]
        assert selection["spans"] == [[9, 17], [0, 17], [0, 3], None, None]

        feed("<C-w>", "k", "<C-f>")
        assert draw(1) == ([1, 14], (2, 2), (1, 5))
        assert draw(2) == ([2, 2], (2, 2), (1, 10))
        assert editor.view_pane(2, 0, 5)["selection"] == selection
    finally:
        editor.close()


def test_half_page_motions_use_each_wrapped_split_height_in_normal_and_visual_modes():
    editor = Editor(Document("\n".join(["0123456789abcdefghij"] * 8)))
    viewports = {1: Viewport(), 2: Viewport()}
    size = (12, 5)  # Half pages are two rows above the separator and three below it.
    try:
        def feed(*keys):
            for key in keys:
                editor.feed(key, viewport_size=size)

        def draw_active():
            pane = editor.pane_layout()["active"]
            height, width = next(box[3:] for box in pane_regions(editor.pane_layout(), *size) if box[0] == pane)
            viewport = viewports[pane]
            state, rows, row, column = document_view(editor.view, editor.view(viewport.top, height), viewport, height, width)
            return state["cursor"], (row, column), (viewport.top, rows[0].left)

        editor.execute("wrap")
        feed(*"6l", "<C-w>", "s")
        assert draw_active() == ([0, 6], (1, 1), (0, 0))
        feed("<C-d>")
        assert draw_active() == ([1, 1], (1, 1), (0, 15))
        feed("<C-u>")
        assert draw_active() == ([0, 6], (1, 1), (0, 0))

        feed("v", "2", "<C-d>")
        assert draw_active() == ([1, 16], (1, 1), (1, 10))
        selection = editor.view(0, 2)["selection"]
        assert selection["anchor"] == [0, 6]
        assert selection["spans"] == [[6, 21], [0, 17]]
        feed("<C-u>")
        assert draw_active() == ([1, 1], (1, 1), (0, 15))
        selection = editor.view(0, 2)["selection"]
        assert selection["anchor"] == [0, 6]
        assert selection["spans"] == [[6, 21], [0, 2]]

        feed("<C-w>", "k")
        assert draw_active() == ([0, 6], (1, 1), (0, 0))
        feed("<C-d>")
        assert draw_active() == ([0, 16], (1, 1), (0, 10))
        feed("<C-u>")
        assert draw_active() == ([0, 6], (1, 1), (0, 0))
        assert editor.view_pane(2, 0, 2)["selection"] == selection
    finally:
        editor.close()


def test_half_page_keys_preserve_insert_mode_bindings(tmp_path):
    path = tmp_path / "indent.py"
    path.write_text("first()\n    second()\nthird()\n")
    editor = Editor(Document.open(path))
    try:
        for key in ("j", "I", "<C-d>", "<C-u>"):
            editor.feed(key, viewport_size=(2, 16))
        assert editor.mode == "insert"
        assert editor.document.line(1) == "second()"
        assert editor.view(0, 3)["cursor"] == [1, 0]
        editor.feed("<C-t>", viewport_size=(2, 16))
        assert editor.document.line(1) == "    second()"
        assert editor.view(0, 3)["cursor"] == [1, 4]
    finally:
        editor.close()


def test_wrapped_page_motions_count_display_only_rows():
    editor = Editor(Document("\tXYZ\nABC"))
    viewport = Viewport()
    try:
        editor.execute("wrap")
        document_view(editor.view, editor.view(0, 2), viewport, 2, 3)
        editor.feed("<C-f>", viewport_size=(2, 3))
        state, rows, row, column = document_view(editor.view, editor.view(0, 2), viewport, 2, 3)
        assert state["cursor"] == [0, 1]  # The intervening screen row only contains a tab continuation.
        assert (rows[0].left, row, column) == (6, 0, 2)
        editor.feed("<C-b>", viewport_size=(2, 3))
        state, rows, row, column = document_view(editor.view, editor.view(0, 2), viewport, 2, 3)
        assert state["cursor"] == [0, 0]
        assert (rows[0].left, row, column) == (0, 0, 0)
    finally:
        editor.close()


def test_page_motions_without_wrap_use_document_lines_and_clamp_at_edges():
    editor = Editor(Document("\n".join(["abcdefghij"] * 12)))
    viewport = Viewport()
    try:
        for key in "j3l":
            editor.feed(key)
        editor.feed("<C-f>")
        assert editor.view(0, 4)["cursor"] == [1, 3]
        document_view(editor.view, editor.view(0, 4), viewport, 4, 5)
        editor.feed("<C-f>", viewport_size=(4, 5))
        state, _, row, column = document_view(editor.view, editor.view(0, 4), viewport, 4, 5)
        assert (state["cursor"], viewport.top, row, column) == ([5, 3], 4, 1, 3)
        for key, expected in [("<C-f>", [11, 3]), ("<C-b>", [0, 3])]:
            editor.feed("9", viewport_size=(4, 5))
            editor.feed(key, viewport_size=(4, 5))
            assert editor.view(0, 4)["cursor"] == expected
    finally:
        editor.close()


def test_inline_hints_shift_screen_cells_without_shifting_a_visual_block():
    editor = Editor(Document("\t界x"))
    try:
        editor.feed("$")
        editor.feed("<C-v>")
        baseline = editor.view(0, 1)
        assert baseline["cursor"] == [0, 2]
        assert baseline["selection"]["spans"] == [[10, 11]]
        hints = [[(1, "p: ", "parameter"), (2, ": 型", "type"), (3, " End", "")]]

        def view(top, height):
            return {**editor.view(top, height), "inlay_hints": hints[top:top + height]}

        styles = SimpleNamespace(attr=lambda *scopes: scopes)
        rendered = []
        screen = SimpleNamespace(addstr=lambda *args: rendered.append(args))
        for wrap in (False, True):
            editor.soft_wrap = wrap
            viewport = Viewport()
            width = 10
            state, rows, row, column = document_view(view, view(0, 4), viewport, 4, width)
            draw_document(screen, state, viewport, 4, width, styles, wrapped=rows)
            assert any((y, x, glyph) == (row, column, "x") and "ui.selection.primary" in scopes
                       for y, x, glyph, scopes in rendered)
            assert any(any(scope and scope.startswith("ui.virtual.inlay-hint") for scope in scopes)
                       and "ui.selection.primary" not in scopes for _, _, _, scopes in rendered)
            assert state["cursor"] == baseline["cursor"]
            assert state["selection"] == baseline["selection"]
            rendered.clear()
        editor.feed("d")
        assert editor.document.text == "\t界"
    finally:
        editor.close()


def test_default_tui_opens_edits_saves_and_quits(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("hello world\n")
    second = tmp_path / "second.txt"
    second.write_text("alternate buffer\n")
    config = tmp_path / "config.toml"
    config.write_text(
        'theme = "warm"\n[editor]\nauto-indent = true\nauto-pairs = true\n'
        '[keys.normal]\n"<C-s>" = ":colorscheme cool"\n'
    )
    themes = tmp_path / "themes"
    themes.mkdir()
    (themes / "warm.toml").write_text('"ui.text" = "#ff0000"\n')
    (themes / "cool.toml").write_text('"ui.text" = "green"\n"ui.selection" = { bg = "red" }\n')
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        process = subprocess.Popen(
            [sys.executable, "-m", "parabola", "--config", str(config), str(path), str(second)],
            stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm-256color"},
        )
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    try:
        output = bytearray()

        def read_output():
            readable, _, _ = select.select([master], [], [], 0)
            if readable:
                try:
                    output.extend(os.read(master, 65_536))
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise

        def screen_drawn():
            read_output()
            return b"\x1b[38;5;196m" in output and b"hello world" in output

        def exited():
            read_output()
            return process.poll() is not None

        eventually(screen_drawn)
        assert b"\x1b[?2004h" in output
        theme_switch = len(output)
        os.write(master, b"\x13")

        def theme_drawn():
            read_output()
            return b"\x1b[32m" in output[theme_switch:] and b"Theme: cool" in output[theme_switch:]

        eventually(theme_drawn)
        output.clear()
        os.write(master, b":themes\rwarm")

        def theme_previewed():
            read_output()
            return (b"Themes:" in output and b"little color" in output
                    and b"\x1b[38;5;196m" in output)

        eventually(theme_previewed)
        output.clear()
        os.write(master, b"\x1b")

        def theme_restored():
            read_output()
            return b"hello world" in output and b"\x1b[32m" in output

        eventually(theme_restored)
        os.write(master, b" ")

        def leader_drawn():
            read_output()
            return b"Space leader" in output and b"f  Files" in output

        eventually(leader_drawn)
        os.write(master, b"f")

        def picker_drawn():
            read_output()
            return b"Files:" in output and b"second.txt" in output

        eventually(picker_drawn)
        os.write(master, b"\x1b")
        output.clear()
        os.write(master, b":bn\r")

        def second_drawn():
            read_output()
            return b"alternate buffer" in output

        eventually(second_drawn)
        output.clear()
        os.write(master, f':vsplit "{path}"\r'.encode())

        def vertical_split_drawn():
            read_output()
            return "│".encode() in output and b"hello world" in output

        eventually(vertical_split_drawn)
        output.clear()
        os.write(master, b"\x17t")

        def horizontal_split_drawn():
            read_output()
            return "─".encode() in output

        eventually(horizontal_split_drawn)
        output.clear()
        os.write(master, b"\x17t")

        def vertical_separator_drawn():
            read_output()
            return "│".encode() in output

        eventually(vertical_separator_drawn)
        output.clear()
        os.write(master, b"\x17s")
        eventually(horizontal_split_drawn)
        os.write(master, b"\x17h\x17o")
        os.write(master, b":bp\r\x16")

        def block_drawn():
            read_output()
            return b"BLOCK" in output and b"\x1b[41m" in output

        eventually(block_drawn)
        os.write(master, b"\x1b")
        os.write(master, b"v5l")

        def visual_drawn():
            read_output()
            return b"VISU" in output

        eventually(visual_drawn)
        os.write(master, b"dqa")

        def recording_drawn():
            read_output()
            return b"recording @a" in output

        eventually(recording_drawn)
        os.write(master, b"A!\x1bq@a.0Q2lQ0")

        def cursors_drawn():
            read_output()
            return b"MULTI" in output

        eventually(cursors_drawn)
        os.write(master, b"iZ\x14\x1b\x0cG$a\x1b[200~\r\n\t(\x1b[A")
        os.write(master, "é\x1b[201~\x1b:wq\r".encode())
        try:
            eventually(exited)
        except AssertionError as error:
            raise AssertionError(output.decode(errors="replace")) from error
        assert process.returncode == 0
        assert path.read_bytes() == "\tZwoZrld!!!\n\t(\x1b[Aé\n".encode()
        assert b"\x1b[?2004l" in output
        assert second.read_bytes() == b"alternate buffer\n"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)


@pytest.mark.parametrize("gutter_width", [0, 2])
def test_tui_wrapped_motions_use_the_active_split_width(tmp_path, gutter_width):
    path = tmp_path / "wrapped.txt"
    digits = "0123456789" * 5
    path.write_text(f"abc界\t{digits}\nlast\n")
    config = tmp_path / "config.toml"
    options = (
        'line-number = "relative"\ngutters = ["line-numbers", "spacer"]\n'
        'whitespace.render = "all"\nstatusline.left = ["mode", "file-base-name"]\n'
    ) if gutter_width else ""
    config.write_text("[editor]\nsoft-wrap = true\n" + options)
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 41, 0, 0))
        process = subprocess.Popen(
            [sys.executable, "-m", "parabola", "--config", str(config), str(path)],
            stdin=slave, stdout=slave, stderr=slave, env={**os.environ, "TERM": "xterm-256color"},
        )
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    try:
        output = bytearray()

        def read_output():
            if select.select([master], [], [], 0)[0]:
                try:
                    output.extend(os.read(master, 65_536))
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise

        def ready():
            read_output()
            return b"\x1b[?2004h" in output

        def exited():
            read_output()
            return process.poll() is not None

        eventually(ready)
        # The tab starts at cell 5 in each 20-cell pane. Its wrapped target
        # moves left by the width of the pane's gutter.
        deleted = 17 - gutter_width
        os.write(master, b":vsplit\r4lgjxgkx:wqa\r")
        eventually(exited)
        assert process.returncode == 0, output.decode(errors="replace")
        assert path.read_text() == f"abc界{digits[:deleted]}{digits[deleted + 1:]}\nlast\n"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)


@pytest.mark.parametrize("gutter", [0, 1])
def test_headless_attach_edit_and_reconnect(tmp_path, monkeypatch, gutter):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text("hello world\nsecond row\n")
    second = tmp_path / "second.txt"
    second.write_text("other file\n")
    config = tmp_path / "config.toml"
    config.write_text('theme = "light"\n[editor]\nwhitespace.render = "all"\n' + ('gutters = ["diff"]\n' if gutter else ''))
    socket_path = "parabola.sock"
    process = subprocess.Popen(
        [sys.executable, "-m", "parabola", "--config", str(config), "--listen", socket_path, str(path), str(second)],
        stderr=subprocess.PIPE,
    )

    def connect():
        try:
            return RemoteEditor(socket_path)
        except (FileNotFoundError, ConnectionRefusedError):
            return None

    try:
        client = eventually(connect)
        try:
            assert stat.S_IMODE(os.stat(socket_path).st_mode) == 0o600
            state = client.view(0, 1)
            assert state["lines"] == ["hello world"]
            assert state["display"].get("gutters", []) == ["diff"] * gutter
            assert state["display"]["whitespace"]["tab"] == "all"
            assert state["theme"]["name"] == "light"
            assert state["theme"]["styles"]["ui.background"]["bg"] == "#f7f8fc"
            client.feed(":")
            for key in "theme dark":
                client.feed(key)
            client.feed("<CR>")
            assert client.view(0, 1)["theme"]["styles"]["ui.background"]["bg"] == "#202530"
            for key in [":", *"themes", "<CR>", *"pinkmare"]:
                client.feed(key)
            state = client.view(0, 24)
            assert state["theme"]["name"] == "dark"
            assert state["picker"]["preview_theme"]["name"] == "pinkmare"
            assert state["picker"]["preview_spans"]
            client.feed("<Esc>")
            assert client.view(0, 24)["theme"]["name"] == "dark"
            for key in [":", *"last-picker", "<CR>", "<CR>"]:
                client.feed(key)
            assert client.view(0, 1)["theme"]["name"] == "pinkmare"
            for key in ["v", "5", "l"]:
                client.feed(key)
            assert client.view(0, 1)["selection"] == {
                "anchor": [0, 0], "linewise": False, "spans": [[0, 6]],
            }
            client.feed("d")
            assert client.view(0, 1)["lines"] == ["world"]
            assert client.view(0, 1)["selection"] is None
            for key in ["<C-v>", "j", "l"]:
                client.feed(key)
            assert client.view(0, 2)["selection"] == {
                "anchor": [0, 0], "linewise": False, "blockwise": True, "spans": [[0, 2], [0, 2]],
            }
            client.feed("d")
            assert client.view(0, 2)["lines"] == ["rld", "cond row"]
            for key in ["Q", "j", "Q", "i", "X", "<Esc>"]:
                client.feed(key)
            state = client.view(0, 2)
            assert state["lines"] == ["Xrld", "Xcond row"]
            assert state["extra_cursors"] == [[0, 0], [1, 0]]
            assert state["cursor_count"] == 2
            client.feed("u")
            assert client.view(0, 2)["lines"] == ["rld", "cond row"]
            client.feed("<C-r>")
            assert client.view(0, 2)["lines"] == ["Xrld", "Xcond row"]
            for key in [":", "b", "n", "<CR>", "x"]:
                client.feed(key)
            state = client.view(0, 1)
            assert state["buffer"] == 2
            assert state["lines"] == ["ther file"]
            client.paste(":\n\t(")
            assert client.view(0, 2)["lines"] == ["t:", "\t(her file"]
            client.feed("u")
            assert client.view(0, 2)["lines"] == ["ther file"]
            assert state["buffers"] == [
                {"number": 1, "path": str(path), "dirty": True},
                {"number": 2, "path": str(second), "dirty": True},
            ]
            for key in [" ", "w", "s", "w", "x"]:
                client.feed(key)
            layout = client.pane_layout()
            assert layout["layout"] == ["horizontal", 1, 2]
            assert layout["active"] == 2
            assert client.view_pane(1, 0, 1)["lines"] == ["ther ile"]
            assert client.view_pane(1, 0, 1)["cursor"] == [0, 0]
            assert client.view_pane(2, 0, 1)["cursor"] == [0, 5]
            for key in ["<C-w>", "k", "u"]:
                client.feed(key)
            assert client.pane_layout()["active"] == 1
            assert client.view_pane(2, 0, 1)["lines"] == ["ther file"]
            for key in "0viwgQwviw":
                client.feed(key)
            assert client.view(0, 1)["marked_selections"] == [[[0, 4]]]
            assert client.view_pane(2, 0, 1)["marked_selections"] == []
            for key in ["<C-w>", "j", "0", "i", "!", "<Esc>", "<C-w>", "k"]:
                client.feed(key)
            assert client.view(0, 1)["marked_selections"] == [[[1, 5]]]
            assert client.view(0, 1)["selection"]["spans"] == [[6, 10]]
            for key in ["c", "Z", "<Esc>"]:
                client.feed(key)
            assert client.view_pane(2, 0, 1)["lines"] == ["!Z Z"]
            client.feed("u")
            assert client.view(0, 1)["lines"] == ["!ther file"]
            client.feed("u")
            assert client.view(0, 1)["lines"] == ["ther file"]
            for key in [":", "q", "<CR>"]:
                client.feed(key)
            assert not client.closed
            assert client.pane_layout()["layout"] == 2
            for key in [":", *"wrap", "<CR>", "0", "g", "j"]:
                client.feed(key, viewport_size=(8, 4 + gutter))
            assert client.view(0, 1)["cursor"] == [0, 4]
            for key in "zt":
                client.feed(key)
            viewport = Viewport()
            _, fragments, row, column = document_view(client.view, client.view(0, 8), viewport, 8, 4 + gutter)
            assert (fragments[0].left, row, column) == (4, 0, gutter)
            for key in "gk":
                client.feed(key, viewport_size=(8, 4 + gutter))
            assert client.view(0, 1)["cursor"] == [0, 0]
            for key in "gj":
                client.feed(key)
            assert client.view(0, 1)["cursor"] == [0, 0]
            for down, up in [("<C-f>", "<C-b>"), ("<C-d>", "<C-u>")]:
                client.feed(down, viewport_size=(1, 4 + gutter))
                assert client.view(0, 1)["cursor"] == [0, 4]
                client.feed(up, viewport_size=(1, 4 + gutter))
                assert client.view(0, 1)["cursor"] == [0, 0]
            for key in "zj":
                client.feed(key, viewport_size=(3, 4 + gutter), viewport_cursor_row=0)
            _, fragments, row, column = document_view(client.view, client.view(0, 3), Viewport(), 3, 4 + gutter)
            assert client.view(0, 1)["cursor"] == [0, 4]
            assert (fragments[0].left, row, column) == (4, 0, gutter)
            for key in (":", *"nowrap", "<CR>", "z", "m"):
                client.feed(key)
            viewport = Viewport()
            state, _, row, column = document_view(client.view, client.view(0, 3), viewport, 3, 4 + gutter)
            assert state["cursor"] == [0, 4]
            assert (viewport.left, row, column) == (2, 0, 2 + gutter)
            for key in "gW":
                client.feed(key, viewport_size=(3, 5 + gutter), viewport_cursor_row=row, viewport_left=viewport.left)
            assert client.view(0, 1)["word_jump_labels"] == [[[5, "a"], [6, "a"]]]
            for key in "aa":
                client.feed(key)
            assert client.view(0, 1)["cursor"] == [0, 5]
        finally:
            client.close()
        # Invalid input from a disconnected client must not end the session.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as invalid:
            invalid.connect(socket_path)
            invalid.sendall(b"\xc1")
        client = eventually(connect)
        try:
            state = client.view(0, 1)
            assert state["dirty"]
            assert state["theme"]["name"] == "pinkmare"
            for key in [":", "w", "q", "<CR>"]:
                client.feed(key)
            assert not client.closed
            assert "No write since last change in buffer 1" in client.view(0, 1)["status"]
            for key in [":", "w", "q", "a", "<CR>"]:
                client.feed(key)
            assert client.closed
        finally:
            client.close()
        assert process.wait(timeout=8) == 0
        assert path.read_bytes() == b"Xrld\nXcond row\n"
        assert second.read_bytes() == b"ther file\n"
        assert not os.path.exists(socket_path)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stderr.close()


def test_gutters_share_geometry_with_wrapped_motion_and_relative_numbers(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text(
        '[editor]\nline-number = "relative"\nsoft-wrap = true\n'
        'gutters = ["diagnostics", "line-numbers", "diff", "spacer"]\n'
    )
    editor = Editor(Document("one\nabcdefgh\n" + "rest\n" * 10), Config.load(config))
    try:
        diff = Diff(["old\n"], ["one\n"], True)
        monkeypatch.setattr(editor, "_gutter_diff", lambda buffer: diff)
        editor.feed("j")
        for key in "gj":
            editor.feed(key, viewport_size=(5, 9))
        viewport = Viewport()
        state, rows, y, x = document_view(editor.view, editor.view(0, 5), viewport, 5, 9)
        assert state["cursor"] == [1, 4]
        assert (y, x) == (2, 5)
        state["diagnostic_spans"][0] = [[0, 1]]
        calls = []
        screen = SimpleNamespace(addstr=lambda *args: calls.append(args))
        styles = SimpleNamespace(attr=lambda *scopes: scopes)
        draw_document(screen, state, viewport, 5, 9, styles, wrapped=rows)
        cells = {(r, c): glyph for r, c, glyph, _ in calls}
        assert (cells[0, 0], cells[0, 1], cells[0, 3]) == ("!", " 1", "~")
        assert cells[1, 1] == " 2" and cells[3, 1] == " 1" and cells[4, 1] == " 2"
        assert (2, 1) not in cells and cells[y, x] == "e"
        assert editor._text_width(1) == 1
        assert document_view(editor.view, editor.view(0, 5), Viewport(), 5, 1)[3] == 0
    finally:
        editor.close()


def test_markers_preserve_tab_cells_selections_and_real_line_endings(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(
        '[editor]\ngutters = []\nsoft-wrap = true\n'
        '[editor.indent-guides]\nrender = true\nskip-levels = 1\ncharacter = "|"\n'
        '[editor.whitespace]\nrender = { tab = "all", space = "trailing", newline = "all" }\n'
        'characters = { tab = ">", tabpad = "-", space = ".", newline = "$" }\n'
    )
    original = "\tfoo bar  \r\n    end"
    editor = Editor(Document(original), Config.load(config))
    try:
        editor.execute("indent-style 2")
        editor.feed("<C-v>")
        viewport = Viewport()
        state, rows, _, _ = document_view(editor.view, editor.view(0, 10), viewport, 10, 5)
        calls = []
        screen = SimpleNamespace(addstr=lambda *args: calls.append(args))
        styles = SimpleNamespace(attr=lambda *scopes: scopes)
        draw_document(screen, state, viewport, 10, 5, styles, wrapped=rows)
        text = "".join(glyph for _, _, glyph, _ in calls if glyph != "~")
        assert text == ">-|-|-|-foo bar..$  | end"
        assert all("ui.selection.primary" in scopes for _, _, _, scopes in calls[:8])
        assert editor.document.text == original and not editor.document.dirty
    finally:
        editor.close()


def test_statusline_sections_use_display_cells_and_buffer_metadata(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(
        '[editor.statusline]\nleft = ["mode", "file-base-name"]\ncenter = ["file-type"]\n'
        'right = ["file-encoding", "file-line-ending", "position"]\n'
    )
    editor = Editor(Document("a\nb", path=tmp_path / "界.go"), Config.load(config))
    try:
        editor.feed("j")
        calls = []
        screen = SimpleNamespace(addstr=lambda *args: calls.append(args))
        styles = SimpleNamespace(attr=lambda *scopes: scopes)
        draw_statusline(screen, 1, 50, styles, editor.view(0, 2), 1, {1: 1})
        cells = {column: glyph for _, column, glyph, _ in calls}
        assert "".join(cells.get(x, "") for x in range(13)) == "NORMAL 界.go"
        assert cells[7] == "界" and cells[9] == "."
        assert cells[24] + cells[25] == "go"
        assert "".join(cells[x] for x in range(38, 50)) == "utf-8 LF 2:1"
    finally:
        editor.close()


@pytest.mark.parametrize("setting", ['gutters = ["other"]', 'line-number = "mixed"',
                                     'indent-guides.character = "界"', 'indent-guides.skip-levels = -1',
                                     'whitespace.render = "sometimes"', 'whitespace.characters.tab = "ab"',
                                     'statusline.left = ["bogus"]'])
def test_invalid_display_settings(tmp_path, setting):
    config = tmp_path / "config.toml"
    config.write_text(f"[editor]\n{setting}\n")
    with pytest.raises(ValueError):
        Config.load(config)
