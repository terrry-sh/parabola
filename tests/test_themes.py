import pytest

from parabola.config import Config
from parabola.editor import Editor
from parabola.theme import load_theme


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
