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

from parabola.document import Document
from parabola.editor import Editor
from parabola.rpc import RemoteEditor
from parabola.terminal import (
    Viewport,
    document_view,
    draw_document,
    wrap_rows,
    wrapped_view,
)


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
        os.write(master, b"\x17s")

        def horizontal_split_drawn():
            read_output()
            return "─".encode() in output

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


def test_headless_attach_edit_and_reconnect(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text("hello world\nsecond row\n")
    second = tmp_path / "second.txt"
    second.write_text("other file\n")
    config = tmp_path / "config.toml"
    config.write_text('theme = "light"\n')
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
            assert state["theme"]["name"] == "light"
            assert state["theme"]["styles"]["ui.background"]["bg"] == "#f7f8fc"
            client.feed(":")
            for key in "theme dark":
                client.feed(key)
            client.feed("<CR>")
            assert client.view(0, 1)["theme"]["styles"]["ui.background"]["bg"] == "#202530"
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
            assert state["theme"]["name"] == "dark"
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
