"""Short commands scoped to the Review workspace."""

import re

from .editing import clipboard_text

ALIASES = {
    "e": "review-refresh",
    "reload": "review-refresh",
    "f": "review-focus",
    "focus": "review-focus",
    "commits": "review-commits",
    "targets": "review-commits",
    "sessions": "reviews",
    "stage": "review-stage",
    "summary": "review-summary",
    "file": "review-export",
}


def set_option(review, option):
    match = re.fullmatch(
        r"(no)?(wrap|worddiff|relativenumber|reviewed|generated|comments|commits|vim|minimal|ignore|untracked)(!?)",
        option,
    )
    if not match:
        review.message = f"Unknown review setting: {option}"
        return
    negative, name, toggle = match.groups()
    field = {
        "worddiff": "words",
        "relativenumber": "relative",
        "reviewed": "hide",
        "comments": "show_comments",
        "commits": "show_commits",
    }.get(name, name)
    value = not negative
    if name == "reviewed":
        value = not value
    if toggle:
        value = not getattr(review, field)
    setattr(review, field, value)
    if name == "generated":
        review.matches = None
        for path, file in review.comparison.files.items():
            if file.generated:
                if value:
                    review.folded.add(path)
                else:
                    review.folded.discard(path)
        if review.path in review.folded:
            review.index = 0
        review.row()
    elif name in ("reviewed", "ignore", "untracked"):
        review.rebuild()
    elif name in ("comments", "commits"):
        if value:
            review.sidebar = True
        elif review.focus == name:
            review.focus = "diff"
    elif name == "wrap":
        review.left = 0
    review.resize(review.width, review.height)
    enabled = not value if name == "reviewed" else value
    review.message = f"{name} {'on' if enabled else 'off'}"


def execute(review, command):
    if not review.ready or review.request:
        return False
    name, _, arg = command.partition(" ")
    address = re.fullmatch(r"(o)?([0-9]{1,9})", command)
    if address:
        review.goto_line("old" if address[1] else "new", int(address[2]))
    elif name in ALIASES:
        review.command(ALIASES[name], arg.strip())
    elif name in ("theme", "themes"):
        review.theme_menu(arg.strip())
    elif command in ("vim", "novim"):
        set_option(review, "vim!" if command == "vim" else "novim")
    elif command == "messages":
        review.messages()
    elif command in ("help", "h"):
        review.help_menu()
    elif command in ("w", "write", "x", "wq"):
        if review.save():
            if command in ("x", "wq"):
                review.leave()
            else:
                review.message = "Review saved"
    elif command in ("clip", "export", "clipq"):
        clipboard_text(review.store.export())
        review.message = "Copied Markdown review"
        if command == "clipq":
            review.leave()
    elif command == "edit":
        review.source()
    elif command == "diff":
        review.style = "unified" if review.layout.mode == "split" else "split"
        review.resize(review.width, review.height)
    elif command in ("zt", "zz", "zb"):
        review.align(command[-1])
    elif name == "set":
        set_option(review, arg.strip())
    elif command in ("reviewed", "generated", "wrap"):
        set_option(review, command + "!")
    elif command in ("clear", "clearc"):
        review.confirm_clear(command == "clear")
    else:
        return False
    return True
