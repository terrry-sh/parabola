from pathlib import Path
from time import monotonic, sleep

from parabola.config import Config
from parabola.document import Document
from parabola.editor import Editor


def finished_picker(editor):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        editor.poll()
        if editor.picker.deadline is None and editor._picker_future is None:
            return editor.view(0, 24)["picker"]
        sleep(0.01)
    raise AssertionError("project picker did not finish")


def keys(editor, *sequence):
    for key in sequence:
        editor.feed(key)


def test_show_directory_reports_the_working_directory_instead_of_the_navigation_root(tmp_path, monkeypatch):
    working = tmp_path / "working directory"
    root = tmp_path / "project"
    working.mkdir()
    root.mkdir()
    monkeypatch.chdir(working)
    editor = Editor(root=root)
    try:
        keys(editor, *":show-directory", "<CR>")
        assert editor.view(0, 1)["status"] == f"Current working directory is {working.resolve()}"
        assert editor.root == root.resolve()

        source = working / "relative.txt"
        source.write_text("found")
        editor.execute("edit relative.txt")
        assert editor.document.path.resolve() == source.resolve()
        assert editor.document.text == "found"
        keys(editor, *":pwd", "<CR>")
        assert editor.view(0, 1)["status"] == f"Current working directory is {working.resolve()}"
    finally:
        editor.close()


def test_change_current_directory_redirects_relative_commands_but_keeps_open_file_paths(tmp_path, monkeypatch):
    working = tmp_path / "working"
    working.mkdir()
    destination = working / "other directory"
    destination.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    original = working / "same.txt"
    original.write_text("original\n")
    target = destination / "same.txt"
    target.write_text("destination\n")
    (destination / "fragment.txt").write_text("inserted\n")
    monkeypatch.chdir(working)
    editor = Editor(Document.open("same.txt"), root=root)
    try:
        keys(editor, "x", *':change-current-directory "other directory"', "<CR>")
        keys(editor, *":pwd", "<CR>")
        assert editor.view(0, 1)["status"] == f"Current working directory is {destination.resolve()}"
        assert Path.cwd() == working.resolve()
        assert editor.root == root.resolve()

        editor.execute("edit same.txt")
        assert editor.document.text == "destination"
        editor.execute("read fragment.txt")
        editor.execute("w")
        assert target.read_text() == "destination\ninserted\n"
        editor.execute("b#")
        assert editor.document.text == "riginal"
        editor.execute("w")
        assert original.read_text() == "riginal\n"

        editor.execute("new")
        keys(editor, "i", *"scratch", "<Esc>")
        editor.execute("w named.txt")
        assert (destination / "named.txt").read_text() == "scratch\n"
    finally:
        editor.close()


def test_cd_preserves_the_previous_directory_on_failure_and_supports_home(tmp_path, monkeypatch):
    destination = tmp_path / "other"
    destination.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    (destination / "file.txt").write_text("not a directory")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(home))
    editor = Editor(root=tmp_path)
    try:
        editor.execute("cd -")
        assert editor.status == "No previous working directory"
        editor.execute("cd other")
        editor.execute("cd file.txt")
        assert editor.status.endswith("is not a directory")
        editor.execute("pwd")
        assert editor.status == f"Current working directory is {destination.resolve()}"
        editor.execute("cd -")
        editor.execute("pwd")
        assert editor.status == f"Current working directory is {tmp_path.resolve()}"
        editor.execute("cd")
        editor.execute("pwd")
        assert editor.status == f"Current working directory is {home.resolve()}"
    finally:
        editor.close()


def test_directory_stack_reports_and_restores_paths_in_pop_order(tmp_path, monkeypatch):
    first = tmp_path / "first directory"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    monkeypatch.chdir(tmp_path)
    editor = Editor(root=tmp_path)
    try:
        editor.execute("show-directory-stack")
        assert editor.status == "Directory stack is empty"
        keys(editor, *':push-directory "first directory"', "<CR>")
        assert editor.cwd == first.resolve()
        editor.execute("pushd ../second")
        assert editor.cwd == second.resolve()
        keys(editor, *":show-directory-stack", "<CR>")
        assert editor.view(0, 1)["status"] == f"{first.resolve()} {tmp_path.resolve()}"
        assert editor.cwd == second.resolve()
        keys(editor, *":pop-directory", "<CR>")
        editor.execute("pwd")
        assert editor.status == f"Current working directory is {first.resolve()}"
        editor.execute("show-directory-stack")
        assert editor.status == str(tmp_path.resolve())
        editor.execute("popd")
        assert editor.cwd == tmp_path.resolve()
        editor.execute("show-directory-stack")
        assert editor.status == "Directory stack is empty"
        editor.execute("popd")
        assert editor.status == "Directory stack is empty"
    finally:
        editor.close()


def test_failed_push_and_pop_directory_leave_the_stack_intact(tmp_path, monkeypatch):
    saved = tmp_path / "saved"
    destination = tmp_path / "destination"
    moved = tmp_path / "moved"
    saved.mkdir()
    destination.mkdir()
    monkeypatch.chdir(tmp_path)
    editor = Editor(root=tmp_path)
    try:
        editor.execute("cd saved")
        editor.execute("pushd ../destination")
        editor.execute("pushd missing")
        assert "No such file or directory" in editor.status
        assert editor.cwd == destination.resolve()

        saved.rename(moved)
        editor.execute("popd")
        assert "No such file or directory" in editor.status
        assert editor.cwd == destination.resolve()

        moved.rename(saved)
        editor.execute("popd")
        assert editor.cwd == saved.resolve()
        editor.execute("popd")
        assert editor.status == "Directory stack is empty"
    finally:
        editor.close()


def test_project_navigation_previews_and_searches_unsaved_buffers(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("ignored/\n*.log\n")
    ignored = tmp_path / "ignored"
    ignored.mkdir()
    (ignored / "module.py").write_text("needle[1]\n")
    (tmp_path / ".hidden.py").write_text("needle[1]\n")
    sub = tmp_path / "src"
    sub.mkdir()
    (sub / ".gitignore").write_text("[z-a]\n!keep.log\n")
    (sub / "keep.log").write_text("needle1\n")
    source, target = sub / "source.py", sub / "target.py"
    source.write_text("needle[1]\n")
    target.write_text("saved_value\n")
    editor = Editor(Document.open(source))
    try:
        assert editor.root == tmp_path.resolve()
        keys(editor, " ")
        state = editor.view(0, 1)
        assert state["cursor"] == [0, 0]
        assert state["leader"]["key"] == " "
        assert ("f", "Files") in state["leader"]["bindings"]
        keys(editor, "<Esc>")
        assert editor.view(0, 1)["leader"] is None
        keys(editor, " ", "f", *"target")
        state = finished_picker(editor)
        assert state["labels"] == ["src/target.py"]
        assert state["preview"] == ["saved_value"]
        assert len(editor.view(0, 1)["buffers"]) == 1
        assert editor.document.path == source
        keys(editor, "<CR>", "I", *"needle[1] # ", "<Esc>")
        editor.execute("b#")
        keys(editor, " ", "/", *"needle[1]")
        state = finished_picker(editor)
        assert state["labels"] == ["src/source.py:1:1: needle[1]", "src/target.py:1:1: needle[1] # saved_value"]
        keys(editor, "<C-r>")
        assert finished_picker(editor)["labels"] == ["src/keep.log:1:1: needle1"]
        keys(editor, "<C-r>", "<C-d>")
        assert finished_picker(editor)["labels"][0] == ".hidden.py:1:1: needle[1]"
        keys(editor, "<Down>", "<C-n>", "<CR>")
        assert editor.document.path == target
        assert editor.view(0, 1)["cursor"] == [0, 0]
        assert editor.document.dirty
        assert target.read_text() == "saved_value\n"
        keys(editor, " ", "'")
        reopened = finished_picker(editor)
        assert reopened["query"] == "needle[1]"
        assert reopened["labels"][reopened["selected"]] == "src/target.py:1:1: needle[1] # saved_value"
        assert reopened["labels"][0] == ".hidden.py:1:1: needle[1]"
        keys(editor, "<Esc>")
        keys(editor, " ", "b", *"source")
        picker = editor.view(0, 1)["picker"]
        assert picker["preview"] == ["needle[1]"]
        keys(editor, "<Esc>")
        assert editor.document.path == target
    finally:
        editor.close()


def test_configurable_leader_and_picker_key(tmp_path):
    path = tmp_path / "parabola.toml"
    path.write_text("[editor]\nleader = '\\'\n[keybindings]\npick-buffer = 'o'\n")
    editor = Editor(Document("text"), config=Config.load(path))
    try:
        keys(editor, " ")
        assert editor.view(0, 1)["cursor"] == [0, 1]
        keys(editor, "\\")
        assert ("o", "Buffers") in editor.view(0, 1)["leader"]["bindings"]
        keys(editor, "o")
        assert editor.view(0, 1)["picker"]["title"] == "Buffers"
    finally:
        editor.close()


def test_command_palette_filters_commands_and_prefills_arguments(tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("chosen")
    editor = Editor(root=tmp_path)
    try:
        keys(editor, " ", "?", *"open file path")
        picker = editor.view(0, 12)["picker"]
        assert picker["title"] == "Command palette"
        assert picker["labels"] == [":edit <path>  Open a file by path"]
        keys(editor, "<CR>")
        assert editor.view(0, 1)["prompt"] == ":edit "
        editor.paste(str(target))
        keys(editor, "<CR>")
        assert editor.document.text == "chosen"
    finally:
        editor.close()


def test_jump_list_previews_live_text_and_preserves_forward_history(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("first\nmiddle\nlast")
    editor = Editor(Document.open(path))
    try:
        keys(editor, "i", "!", "<Esc>", "G", " ", "j")
        picker = editor.view(0, 12)["picker"]
        assert picker["labels"] == ["notes.txt:1:1"]
        assert picker["preview"] == ["!first", "middle", "last"]
        keys(editor, "<CR>")
        assert editor.cursor == 0
        keys(editor, "<C-i>")
        assert editor.document.coordinates(editor.cursor) == (2, 0)
    finally:
        editor.close()


def test_jump_picker_restores_saved_marked_ranges_after_edits_and_undo():
    editor = Editor(Document("alpha\nbravo\ncharlie"))
    try:
        keys(editor, *"vllgQj0vll", "<C-s>", "<Esc>", "<C-l>", "k", "0", "i", "!", "<CR>", "<Esc>")
        assert editor.document.text == "!\nalpha\nbravo\ncharlie"
        keys(editor, " ", "j")
        assert editor.view(0, 4)["picker"]["labels"] == ["[No Name] b1:3:3 (selection)"]
        keys(editor, "<CR>")
        state = editor.view(0, 4)
        assert state["selection"]["spans"] == [None, None, [0, 3], None]
        assert state["marked_selections"] == [[], [[0, 3]], [], []]

        keys(editor, "<Tab>", "u", " ", "j", "<Down>", "<CR>")
        state = editor.view(0, 3)
        assert state["selection"]["spans"] == [None, [0, 3], None]
        assert state["marked_selections"] == [[[0, 3]], [], []]
    finally:
        editor.close()


def test_file_explorer_opens_nested_files_and_reopens_expanded_tree(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    target = package / "module.py"
    target.write_text("value = 1")
    (tmp_path / ".settings").write_text("hidden")
    (tmp_path / "readme.txt").write_text("root")
    editor = Editor(root=tmp_path)
    try:
        keys(editor, " ", "e")
        state = editor.view(0, 12)["picker"]
        assert state["labels"] == ["▸ package/", "  readme.txt"]
        assert state["preview"] == ["module.py"]
        keys(editor, "<Right>", "<Down>", "<CR>")
        assert editor.document.path == target
        keys(editor, " ", "'")
        state = editor.view(0, 12)["picker"]
        assert state["labels"][state["selected"]] == "    module.py"
        keys(editor, "<Left>", "<Left>", "<C-d>")
        assert editor.view(0, 12)["picker"]["labels"] == ["▸ package/", "  .settings", "  readme.txt"]
        keys(editor, "<Esc>", " ", ".")
        assert editor.view(0, 12)["picker"]["labels"] == ["  module.py"]
    finally:
        editor.close()
