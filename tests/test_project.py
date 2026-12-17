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
