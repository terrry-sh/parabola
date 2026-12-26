import pytest

from parabola.config import Config
from parabola.editor import Editor
from parabola.theme import BUILTIN_NAMES, load_theme


def test_xdg_theme_uses_inherited_styles_and_child_palette(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    directory = tmp_path / "parabola" / "themes"
    directory.mkdir(parents=True)
    (directory.parent / "config.toml").write_text('theme = "child"\n')
    (directory / "child.toml").write_text('inherits = "parent"\n[palette]\nink = "#654321"\n')
    (directory / "parent.toml").write_text(
        'comment = { fg = "ink", modifiers = ["italic"] }\n[palette]\nink = "#123456"\n'
    )
    config = Config.load()
    editor = Editor(config=config)
    try:
        theme = editor.view(0, 1)["theme"]
        assert theme["name"] == "child"
        assert theme["styles"]["comment"] == {"fg": "#654321", "modifiers": ["italic"]}
        assert theme["styles"]["string"] == {"fg": "green"}
        editor.execute("theme")
        assert editor.status == "Theme: child"
    finally:
        editor.close()


@pytest.mark.parametrize(("definition", "message"), [
    ('inherits = "broken"', "inheritance cycle"),
    ('inherits = "../missing"', "inherits: Theme names"),
    ('inherits = "missing"', "Unknown theme: missing"),
    ('comment = "mistyped"', "comment.fg: expected a color"),
    ('comment = { modifiers = ["unrecognized"] }', "comment: invalid style modifiers"),
    ('palette = []', "palette must be a TOML table"),
])
def test_bad_theme_leaves_active_theme_in_place(tmp_path, definition, message):
    (tmp_path / "broken.toml").write_text(definition)
    editor = Editor(config=Config(theme_directory=tmp_path))
    try:
        before = editor.view(0, 1)["theme"]
        with pytest.raises(ValueError, match=message):
            load_theme("broken", tmp_path)
        editor.execute("theme broken")
        state = editor.view(0, 1)
        assert message in state["status"]
        assert state["theme"] == before
    finally:
        editor.close()


def test_theme_picker_discovers_previews_and_applies_without_persisting(tmp_path):
    config_path = tmp_path / "config.toml"
    config_text = 'theme = "dark"\n'
    config_path.write_text(config_text)
    directory = tmp_path / "themes"
    directory.mkdir()
    (directory / "custom.toml").write_text('"keyword" = "#123456"\n')
    (directory / "pinkmare.toml").write_text('"keyword" = "#abcdef"\n')
    (directory / "default.toml").write_text('"keyword" = "red"\n')
    (directory / "invalid name.toml").touch()
    (directory / "folder.toml").mkdir()
    editor = Editor(config=Config.load(config_path))
    try:
        before = editor.view(0, 1)["theme"]
        editor.execute("themes")
        picker = editor.view(0, 100)["picker"]
        assert picker["title"] == "Themes"
        expected = sorted(BUILTIN_NAMES | {"custom"}, key=str.casefold)
        assert picker["labels"] == [f"{name} (active)" if name == "dark" else name for name in expected]
        assert picker["labels"][picker["selected"]] == "dark (active)"
        assert picker["preview_theme"] == before
        assert any(span[2] == "keyword" for row in picker["preview_spans"] for span in row)

        editor.feed("<Down>")
        assert editor.view(0, 24)["picker"]["preview_theme"]["name"] == "dark_plus"
        editor.feed("<C-p>")
        assert editor.view(0, 24)["picker"]["preview_theme"] == before
        editor.paste("PINK")
        state = editor.view(0, 24)
        assert state["picker"]["labels"] == ["pinkmare"]
        assert state["picker"]["preview_theme"]["styles"]["keyword"]["fg"] == "#abcdef"
        assert state["theme"] == before
        editor.feed("<Esc>")
        assert editor.view(0, 24)["theme"] == before
        assert editor.picker is None

        editor.execute("last-picker")
        assert editor.view(0, 24)["picker"]["query"] == "PINK"
        editor.feed("<CR>")
        state = editor.view(0, 24)
        assert state["picker"] is None
        assert state["theme"]["name"] == "pinkmare"
        assert state["theme"]["styles"]["keyword"]["fg"] == "#abcdef"
        assert state["status"] == "Theme: pinkmare"
        assert config_path.read_text() == config_text
        editor.execute("themes")
        picker = editor.view(0, 24)["picker"]
        assert picker["labels"][picker["selected"]] == "pinkmare (active)"
    finally:
        editor.close()


def test_theme_picker_handles_errors_no_matches_and_command_palette(tmp_path):
    (tmp_path / "broken.toml").write_text('inherits = "missing"\n')
    editor = Editor(config=Config(theme_directory=tmp_path))
    try:
        before = editor.view(0, 1)["theme"]
        editor.execute("command-palette")
        editor.paste("browse color themes")
        assert editor.view(0, 24)["picker"]["labels"] == [":themes  Browse and preview color themes"]
        editor.feed("<CR>")
        editor.paste("broken")
        picker = editor.view(0, 24)["picker"]
        assert picker["preview_theme"] is None
        assert "Unknown theme" in " ".join(picker["preview"])
        editor.feed("<CR>")
        assert editor.picker is not None
        assert editor.view(0, 24)["theme"] == before
        editor.paste("x")
        picker = editor.view(0, 24)["picker"]
        assert picker["labels"] == []
        assert picker["preview_theme"] is None
        editor.feed("<CR>")
        assert editor.picker is not None
        editor.feed("<Esc>")
        assert editor.view(0, 24)["theme"] == before
    finally:
        editor.close()
