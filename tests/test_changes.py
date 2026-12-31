import subprocess
from time import monotonic, sleep

from parabola.document import Document
from parabola.editor import Editor


def git(root, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Parabola", "-c", "user.email=parabola@example.test",
         "-c", "commit.gpgsign=false", *args], cwd=root, check=True, capture_output=True,
    ).stdout


def eventually(editor, check, *, height=60):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        editor.poll()
        state = editor.view(0, height)
        if check(state):
            return state
        sleep(0.01)
    raise AssertionError(state)


def keys(editor, *sequence):
    for key in sequence:
        editor.feed(key)


def test_changes_preview_edits_real_buffer_and_preserves_cursor_and_undo(tmp_path):
    git(tmp_path, "init", "-q")
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    original = [f"line {number}" for number in range(40)]
    first.write_text("\n".join(original) + "\n")
    second.write_text("before\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    modified = original.copy()
    modified[12] = "new line"
    modified[30] = "another hunk"
    first.write_text("\n".join(modified) + "\n")
    second.write_text("after\n")

    editor = Editor(root=tmp_path)
    try:
        keys(editor, " ", "g")
        state = eventually(editor, lambda state: bool(state["changes"]["rows"]))
        assert state["buffers"] == [{"number": 1, "path": "", "dirty": False}]
        assert state["changes"]["labels"] == ["[W] a.txt", "[W] b.txt"]
        rows = state["changes"]["rows"]
        assert {"kind": "delete", "text": "line 12"} in rows
        assert any(row["kind"] == "fold" for row in rows)
        assert all("line" not in row for row in rows)

        keys(editor, "<CR>")
        state = editor.view(0, 60)
        assert state["cursor"] == [12, 0]
        assert state["changes"]["rows"][state["changes"]["cursor_row"]]["line"] == 12
        keys(editor, "I", "!")
        state = editor.view(0, 60)
        assert state["mode"] == "insert"
        assert any(row.get("line") == 12 and row["text"] == "!new line" for row in state["changes"]["rows"])
        assert first.read_text().splitlines()[12] == "new line"
        keys(editor, "<Esc>", "]", "c")
        assert editor.view(0, 8)["cursor"] == [30, 0]
        keys(editor, "[", "G")
        assert editor.view(0, 8)["cursor"] == [12, 0]
        keys(editor, "]", "G")
        state = editor.view(0, 8)
        assert state["cursor"] == [30, 0]
        assert state["changes"]["rows"][state["changes"]["cursor_row"]]["line"] == 30
        keys(editor, "1", "0", "k")
        state = editor.view(0, 8)
        assert state["cursor"] == [20, 0]
        assert state["changes"]["rows"][state["changes"]["cursor_row"]]["line"] == 20

        keys(editor, "<F3>", "j", "<CR>")
        eventually(editor, lambda state: state["path"] == str(second) and state["changes"]["focus"] == "editor")
        keys(editor, "<F3>", "k", "<CR>")
        state = eventually(editor, lambda state: state["path"] == str(first) and state["changes"]["focus"] == "editor")
        assert state["cursor"] == [20, 0]
        keys(editor, "u")
        assert editor.document.line(12) == "new line"
        keys(editor, "<C-r>")
        editor.execute("w")
        assert first.read_text().splitlines()[12] == "!new line"
        keys(editor, "<F3>", "<Esc>")
        state = eventually(editor, lambda state: "replace" in state["git_marks"])
        assert state["changes"] is None
        assert state["git_marks"][12] == "replace"
    finally:
        editor.close()


def test_first_and_last_hunk_jumps_skip_intermediate_hunks_and_recall_the_origin(tmp_path):
    git(tmp_path, "init", "-q")
    path = tmp_path / "hunks.txt"
    lines = [f"line {number}" for number in range(60)]
    path.write_text("\n".join(lines) + "\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    lines[5] = "first hunk"
    lines[24] = "middle hunk"
    lines.pop()
    path.write_text("\n".join(lines) + "\n")

    editor = Editor(Document.open(path))
    try:
        state = eventually(editor, lambda state: state["git_marks"].count("replace") == 2)
        last = len(lines) - 1
        assert state["git_marks"][last] == "delete"
        keys(editor, *"36G3l]G")
        assert editor.view(0, 60)["cursor"] == [last, 0]
        keys(editor, "<C-o>")
        assert editor.view(0, 60)["cursor"] == [35, 3]
        keys(editor, "[", "G")
        assert editor.view(0, 60)["cursor"] == [5, 0]
        keys(editor, "<C-o>")
        assert editor.view(0, 60)["cursor"] == [35, 3]

        keys(editor, *"[G]c")
        assert editor.view(0, 60)["cursor"] == [24, 0]
        keys(editor, *"]G[c")
        assert editor.view(0, 60)["cursor"] == [24, 0]
    finally:
        editor.close()


def test_staged_comparison_is_read_only_and_refreshes_when_the_index_changes(tmp_path):
    git(tmp_path, "init", "-q")
    path = tmp_path / "a file.txt"
    path.write_text("committed\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    path.write_text("staged\n")
    git(tmp_path, "add", ".")
    path.write_text("committed\n")

    editor = Editor(Document.open(path))
    try:
        editor.execute("changes")
        state = eventually(editor, lambda state: state["changes"]["note"] == "No text changes")
        assert state["changes"]["labels"] == ["[SW] a file.txt"]
        assert state["changes"]["rows"] == []
        keys(editor, "<Tab>")
        state = eventually(editor, lambda state: bool(state["changes"]["rows"]))
        assert state["changes"]["staged"]
        assert state["changes"]["rows"] == [
            {"kind": "delete", "text": "committed"},
            {"kind": "insert", "text": "staged"},
        ]
        keys(editor, "<CR>", "i", "x")
        assert editor.document.text == "committed"
        assert editor.view(0, 10)["changes"]["focus"] == "list"
        path.write_text("different staged\n")
        git(tmp_path, "add", ".")
        path.write_text("committed\n")
        state = eventually(editor, lambda state: any(row["text"] == "different staged"
                                                     for row in state["changes"]["rows"]))
        assert state["changes"]["labels"] == ["[SW] a file.txt"]
    finally:
        editor.close()


def test_unsaved_paths_join_git_status_without_losing_active_file_on_undo(tmp_path):
    git(tmp_path, "init", "-q")
    tracked = tmp_path / "tracked.txt"
    tracked.write_text("base\n")
    (tmp_path / ".gitignore").write_text("ignored.txt\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    new = tmp_path / "new.txt"

    editor = Editor(Document.open(tracked))
    try:
        keys(editor, "I", "!", "<Esc>")
        editor.open_path(tmp_path / "ignored.txt")
        keys(editor, "i", "!", "<Esc>")
        editor.open_path(new)
        keys(editor, "i", "x", "<Esc>")
        editor.execute("files")
        eventually(editor, lambda state: state["picker"]["labels"] == ["[*] new.txt", "[*] tracked.txt"])
        keys(editor, "<Esc>")
        editor.execute("changes")
        state = eventually(editor, lambda state: bool(state["changes"]["rows"]))
        assert state["changes"]["labels"] == ["[*] new.txt", "[*] tracked.txt"]
        assert state["changes"]["rows"] == [{"kind": "insert", "text": "x", "no_newline": True}]
        keys(editor, "<CR>", "u")
        state = eventually(editor, lambda state: state["changes"]["labels"] == ["[*] tracked.txt"])
        assert state["changes"]["focus"] == "editor"
        assert state["changes"]["selected"] is None
        assert state["path"] == str(new)
        assert state["lines"] == [""]
        assert not new.exists()
    finally:
        editor.close()


def test_changes_can_preview_unborn_head_binary_and_deleted_paths(tmp_path):
    git(tmp_path, "init", "-q")
    path = tmp_path / "a.txt"
    path.write_text("added\n")
    (tmp_path / "b.bin").write_bytes(b"\0abc")
    git(tmp_path, "add", "a.txt")
    editor = Editor(root=tmp_path)
    try:
        editor.execute("changes")
        state = eventually(editor, lambda state: bool(state["changes"]["rows"]))
        assert state["changes"]["labels"] == ["[S] a.txt", "[?] b.bin"]
        assert state["changes"]["rows"] == [{"kind": "insert", "text": "added"}]
        keys(editor, "j")
        eventually(editor, lambda state: state["changes"]["note"] == "Binary or non-UTF-8 file")
        keys(editor, "<CR>")
        assert editor.view(0, 10)["changes"]["focus"] == "list"
        git(tmp_path, "commit", "-qm", "base")
        path.unlink()
        keys(editor, "k")
        state = eventually(editor, lambda state: state["changes"]["rows"] == [{"kind": "delete", "text": "added"}])
        assert state["changes"]["labels"] == ["[W] a.txt", "[?] b.bin"]
        keys(editor, "<CR>")
        assert editor.view(0, 10)["status"] == "No working file to edit"
    finally:
        editor.close()


def test_changes_starts_on_active_file_and_uses_the_original_path_for_renames(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / ".gitattributes").write_text("*.txt text eol=crlf\n")
    source = tmp_path / "old name.txt"
    source.write_bytes(b"first\r\nsecond\r\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    target = tmp_path / "renamed name.txt"
    git(tmp_path, "mv", source.name, target.name)
    target.write_bytes(b"first\r\ndifferent\r\n")
    (tmp_path / "a.txt").write_text("untracked\n")
    editor = Editor(Document.open(target))
    try:
        editor.execute("changes")
        editor.view(0, 10)  # The first view can arrive before Git status.
        state = eventually(editor, lambda state: bool(state["changes"]["rows"]))
        assert state["changes"]["path"] == target.name
        assert state["changes"]["labels"] == ["[?] a.txt", "[SW] renamed name.txt ← old name.txt"]
        assert state["changes"]["rows"] == [
            {"kind": "context", "text": "first"},
            {"kind": "delete", "text": "second"},
            {"kind": "insert", "text": "different"},
        ]
        keys(editor, "<Tab>")
        state = eventually(editor, lambda state: state["changes"]["note"] == "No text changes")
        assert state["changes"]["staged"]
        assert state["changes"]["labels"] == ["[SW] renamed name.txt ← old name.txt"]
    finally:
        editor.close()


def test_revert_hunk_in_editor_is_one_buffer_edit_with_eof_undo(tmp_path):
    git(tmp_path, "init", "-q")
    path = tmp_path / "a"
    path.write_bytes(b"one\r\ntwo\r\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    path.write_bytes(b"one\r\nthree")
    editor = Editor(Document.open(path))
    try:
        eventually(editor, lambda state: "replace" in state["git_marks"])
        keys(editor, "]", "c")
        editor.execute("revert-hunk")
        assert editor.document.text == "one\r\ntwo"
        assert editor.document.final_ending == "\r\n"
        assert path.read_bytes() == b"one\r\nthree"
        keys(editor, "u")
        assert editor.document.text == "one\r\nthree"
        assert editor.document.final_ending == ""
        assert not editor.document.dirty
        keys(editor, "<C-r>")
        assert editor.document.text == "one\r\ntwo"
        assert editor.document.final_ending == "\r\n"
    finally:
        editor.close()


def test_changes_revert_last_hunk_and_undo_via_keyboard(tmp_path):
    git(tmp_path, "init", "-q")
    path = tmp_path / "example"
    original = b"first\nsecond\nthird\n"
    edited = b"first\nsecond\n"
    path.write_bytes(original)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    path.write_bytes(edited)
    editor = Editor(root=tmp_path)
    try:
        keys(editor, " ", "g")
        eventually(editor, lambda state: bool(state["changes"]["rows"]))
        keys(editor, "<CR>")
        eventually(editor, lambda state: state["changes"]["focus"] == "editor")
        keys(editor, ":", *"revert-hunk", "<CR>")
        assert editor.document.text == "first\nsecond\nthird"
        assert editor.document.dirty
        keys(editor, "u")
        assert editor.document.text == "first\nsecond"
        assert not editor.document.dirty
        assert path.read_bytes() == edited
        assert git(tmp_path, "show", ":example") == original
    finally:
        editor.close()
