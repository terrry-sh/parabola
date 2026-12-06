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
    parser = argparse.ArgumentParser(prog="parabola", description="Edit a file using Vim-style keys.")
    parser.add_argument("file", type=Path, nargs="?", help="UTF-8 file to open or create")
    parser.add_argument("--config", type=Path, help="override the TOML configuration path")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--listen", type=Path, metavar="SOCKET", help="run headless on a local Unix socket")
    mode.add_argument("--connect", type=Path, metavar="SOCKET", help="attach the TUI to a running instance")
    args = parser.parse_args(argv)
    if args.connect is not None and (args.file is not None or args.config is not None):
        parser.error("--connect uses the server's file and configuration")
    if args.connect is None and args.file is None:
        parser.error("a file is required")
    editor = None
    try:
        if args.connect is not None:
            editor = RemoteEditor(args.connect)
        else:
            editor = Editor(Document.open(args.file), Config.load(args.config), enable_languages=True)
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
