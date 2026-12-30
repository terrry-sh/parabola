"""The Parabola terminal entry point."""

import argparse
import curses
import signal
import sys
from pathlib import Path

from .config import Config
from .document import Document
from .editor import Editor
from .project import git_root
from .review_store import saved_output
from .rpc import RemoteEditor, serve
from .terminal import run


def interrupt(_signal, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    parser = argparse.ArgumentParser(prog="parabola", description="Edit files using Vim-style keys.")
    parser.add_argument("files", metavar="path", type=Path, nargs="*", help="project directory or UTF-8 files")
    parser.add_argument("--config", type=Path, help="override the TOML configuration path")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--review", metavar="TARGET", help="review a Git comparison, working, unstaged or staged")
    view.add_argument("--list-reviews", action="store_true", help="list saved local reviews and exit")
    parser.add_argument("--stdout", action="store_true", help="print saved feedback for --review TARGET and exit")
    parser.add_argument("--json", action="store_true", help="use JSON with --list-reviews or --stdout")
    view.add_argument("--changes", action="store_true", help="open the Git Changes view")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--listen", type=Path, metavar="SOCKET", help="run headless on a local Unix socket")
    mode.add_argument("--connect", type=Path, metavar="SOCKET", help="attach the TUI to a running instance")
    args = parser.parse_args(argv)
    if args.stdout and not args.review:
        parser.error("--stdout requires --review TARGET")
    if args.json and not (args.stdout or args.list_reviews):
        parser.error("--json requires --list-reviews or --stdout")
    if (args.stdout or args.list_reviews) and (args.listen or args.connect or len(args.files) != 1):
        parser.error("reading saved reviews takes one local project path and no socket")
    if args.connect is not None and (args.files or args.config is not None or args.changes or args.review):
        parser.error("--connect uses the server's files, configuration, and startup view")
    if args.connect is None and not args.files:
        parser.error("a project directory or file is required")
    editor = None
    try:
        if args.stdout or args.list_reviews:
            path = args.files[0].expanduser().resolve()
            root = git_root(path if path.is_dir() else path.parent)
            if root is None:
                raise ValueError("No Git repository found")
            sys.stdout.write(saved_output(root, args.review, args.json))
            return 0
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
                if not args.changes and not args.review:
                    editor.execute("files")
            else:
                editor = Editor(Document.open(first), config, enable_languages=True)
            for path in others:
                editor.open_path(path, activate=False)
            if args.changes:
                editor.execute("changes")
            elif args.review:
                editor.execute("review " + args.review)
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
