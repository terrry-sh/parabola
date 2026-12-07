from time import monotonic, sleep

import pytest

from parabola.config import Config
from parabola.document import Document
from parabola.editor import Editor
from parabola.languages import Highlighting, detect


@pytest.mark.parametrize(("file", "text", "language", "kind"), [
    ("file.py", 'print("界")', "python", "string"),
    ("file.rs", "fn main() {}", "rust", "keyword"),
    ("file.md", "# Heading", "markdown", "keyword"),
    ("file.yaml", "key: true", "yaml", "keyword"),
    ("file.toml", "key = 1", "toml", "number"),
    ("file.json", '{"界": false}', "json", "keyword"),
])
def test_bundled_highlighting(file, text, language, kind):
    doc = Document(text)
    assert detect(file, text) == language
    spans = Highlighting(language).visible(doc, 0, 1)[0]
    assert any(style == kind and 0 <= start < end <= len(text) for start, end, style in spans)


def test_bundled_ty_ruff_diagnostics_fixes_and_format(tmp_path):
    path = tmp_path / "example.py"
    path.write_text('import os\nx: int = "bad"\ny= 1\n')
    editor = Editor(Document.open(path), enable_languages=True)

    try:
        wait_for(editor, lambda: {server.name for server, _ in editor.services.diagnostics} == {"ty", "ruff"})
        editor.execute("fix")
        wait_for(editor, lambda: editor.services.choices)
        index = next(index for index, choice in enumerate(editor.services.choices, 1)
                     if "Remove unused import" in choice.title)
        editor.execute(f"pick {index}")
        assert editor.document.text == 'x: int = "bad"\ny= 1'
        editor.execute("format")
        wait_for(editor, lambda: editor.document.text == 'x: int = "bad"\ny = 1')
        editor.feed("u")
        assert editor.document.text == 'x: int = "bad"\ny= 1'
    finally:
        editor.close()


def wait_for(editor, check):
    deadline = monotonic() + 8
    while monotonic() < deadline:
        editor.poll()
        if check():
            return
        sleep(0.02)
    pytest.fail(f"Language server action timed out: {editor.status}; {editor.services.missing}")


def test_ty_definition_and_completion(tmp_path):
    path = tmp_path / "example.py"
    path.write_text('def demo():\n    pass\n\ndemo()\nx: str = "hello"\nx.uppe\n')
    editor = Editor(Document.open(path), enable_languages=True)
    try:
        wait_for(editor, lambda: any(server.name == "ty" and server.capabilities
                                     for server in editor.services.servers))
        editor.cursor = editor.document.offset(3, 1)
        editor.execute("definition")
        wait_for(editor, lambda: editor.document.coordinates(editor.cursor) == (0, 4))
        editor.cursor = editor.document.offset(5, 5)
        editor.execute("complete")
        wait_for(editor, lambda: any(choice.title == "upper" for choice in editor.services.choices))
        index = next(index for index, choice in enumerate(editor.services.choices, 1)
                     if choice.title == "upper")
        editor.execute(f"pick {index}")
        assert editor.document.line(5) == "x.upper"
    finally:
        editor.close()


def test_external_server_override_reports_missing_server(tmp_path):
    file = tmp_path / "data.json"
    file.write_text('{"enabled":true}')
    settings = tmp_path / "config.toml"
    settings.write_text('[language.json]\nservers = ["custom"]\n'
                        '[language-server.custom]\ncommand = ["nonexistent-parabola-test-server"]\n')
    editor = Editor(Document.open(file), Config.load(settings), enable_languages=True)
    try:
        editor.execute("servers")
        assert editor.status == "Servers: none; unavailable: custom"
        assert editor.view(0, 1)["highlights"]
    finally:
        editor.close()


def test_cross_file_definition_preserves_unsaved_source_buffer(tmp_path):
    source = tmp_path / "example.py"
    target = tmp_path / "helpers.py"
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "example"\nversion = "0.1.0"\n')
    source.write_text("from helpers import finish\nfinish()\n")
    target.write_text("def finish():\n    return 1\n")
    editor = Editor(Document.open(source), enable_languages=True)
    try:
        for key in ["G", "A", " ", "#", "X", "<Esc>", "0"]:
            editor.feed(key)
        wait_for(editor, lambda: any(server.name == "ty" and server.capabilities
                                     for server in editor.services.servers))
        previous_services = editor.services
        editor.execute("definition")
        wait_for(editor, lambda: editor.document.path == target)
        assert editor.view(0, 2)["cursor"] == [0, 4]
        assert previous_services.servers == []
        editor.execute("b#")
        assert editor.document.path == source
        assert editor.document.line(1) == "finish() #X"
        assert editor.document.dirty
        assert source.read_text() == "from helpers import finish\nfinish()\n"
    finally:
        editor.close()
