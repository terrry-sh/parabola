"""An isolated modal editor for review comments and replacement text."""

from .config import Config
from .document import Document
from .editor import Editor


class DraftEditor(Editor):
    def __init__(self, text, root, *, suggestion=False, vim=True):
        super().__init__(Document(text), Config(auto_indent=suggestion), root=root)
        self.result = None
        if not suggestion or not vim:
            self.cursor = self.document.line_start(self.document.line_count - 1)
            self.feed("A")

    def _run(self, command, *, remember=True):
        if command.name in {"leader_command", "window_command", "open_file_at_cursor", "picker"}:
            self.status = "Finish the comment before navigating"
            return
        super()._run(command, remember=remember)

    def execute(self, command):
        # Even during macro playback a draft must not open or write files.
        command = command.strip()
        if command in ("w", "wq", "x"):
            self.result = "save"
        elif command in ("q", "q!"):
            self.result = "cancel"
        elif command.startswith(("s/", "%s/", "'<,'>s/")):
            super().execute(command)
        else:
            self.status = "Use :w to save or :q to cancel"
