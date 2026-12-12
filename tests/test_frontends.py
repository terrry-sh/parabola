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
from time import monotonic, sleep

from parabola.rpc import RemoteEditor


def eventually(check, timeout=8):
    end = monotonic() + timeout
    while monotonic() < end:
        result = check()
        if result:
            return result
        sleep(0.02)
    raise AssertionError("timed out waiting for editor")


def test_default_tui_opens_edits_saves_and_quits(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("hello world\n")
    second = tmp_path / "second.txt"
    second.write_text("alternate buffer\n")
    config = tmp_path / "config.toml"
    config.write_text('theme = "warm"\n')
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
        theme_switch = len(output)
        os.write(master, b":colorscheme cool\r")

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
        os.write(master, b"iZ\x1b:wq\r")
        try:
            eventually(exited)
        except AssertionError as error:
            raise AssertionError(output.decode(errors="replace")) from error
        assert process.returncode == 0
        assert path.read_bytes() == b"ZwoZrld!!!\n"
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
            assert state["buffers"] == [
                {"number": 1, "path": str(path), "dirty": True},
                {"number": 2, "path": str(second), "dirty": True},
            ]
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
