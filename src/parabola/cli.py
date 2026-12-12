"""The Parabola terminal entry point."""

import argparse
import curses
import signal
import sys
from pathlib import Path

from .config import Config
from .document import Document
from .editor import Editor
from .rpc import RemoteEditor, serve
from .terminal import run


def interrupt(_signal, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(prog="parabola", description="Edit files using Vim-style keys.")
    parser.add_argument("files", metavar="path", type=Path, nargs="*", help="project directory or UTF-8 files")
    parser.add_argument("--config", type=Path, help="override the TOML configuration path")
    parser.add_argument("--changes", action="store_true", help="open the Git Changes view")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--listen", type=Path, metavar="SOCKET", help="run headless on a local Unix socket")
    mode.add_argument("--connect", type=Path, metavar="SOCKET", help="attach the TUI to a running instance")
    args = parser.parse_args(argv)
    if args.connect is not None and (args.files or args.config is not None or args.changes):
        parser.error("--connect uses the server's files, configuration, and startup view")
    if args.connect is None and not args.files:
        parser.error("a project directory or file is required")
    editor = None
    try:
        if args.connect is not None:
            editor = RemoteEditor(args.connect)
        else:
            first, *others = args.files
            first = first.expanduser()
            config = Config.load(args.config)
            if first.is_dir():
                if others:
                    parser.error("a directory launch takes one path")
                editor = Editor(config=config, enable_languages=True, root=first)
                if not args.changes:
                    editor.execute("files")
            else:
                editor = Editor(Document.open(first), config, enable_languages=True)
            for path in others:
                editor.open_path(path, activate=False)
            if args.changes:
                editor.execute("changes")
        if args.listen is not None:
            previous = signal.signal(signal.SIGTERM, interrupt)
            try:
                serve(editor, args.listen)
            finally:
                signal.signal(signal.SIGTERM, previous)
        else:
            curses.wrapper(run, editor)
    except KeyboardInterrupt:
        return 130
    except (OSError, TypeError, ValueError, curses.error) as error:
        print(f"parabola: {error}", file=sys.stderr)
        return 1
    finally:
        if editor is not None:
            editor.close()
    return 0
