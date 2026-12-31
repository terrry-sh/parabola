"""Review workspace shared by the local and attached terminal."""

from collections import Counter, OrderedDict, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

import regex

from . import review_commands
from . import review_git as repository
from .changes import display_path, read_worktree
from .editing import clipboard_text
from .input import ExBinding, InputEngine, Paste
from .project import ignore_spec
from .review_diff import Layout, Row, load_file
from .review_panels import comment_label, sidebar
from .review_revert import HunkEdit
from .review_search import Matches
from .review_store import ReviewStore, location, saved_reviews
from .theme import available_theme_names, load_theme

UP = ("k", "<Up>", "<C-p>")
DOWN = ("j", "<Down>", "<C-n>")
LAYOUTS = ("unified", "split", "collapsed")
HELP = """Navigation
F  fuzzy file picker    z  focus one file    o  review scope
Ctrl-R in search or path prompt  toggle regex    X  exclude paths
I  suggest replacement    v then s  suggest for selected lines
l then Space  select commits    Enter  review together
:review working    :review staged    :review unstaged
:review main --working   :review-watch  auto-refresh
:set ignore!  toggle .tuicrignore    :set untracked!  toggle new files
:review-checkpoint  record progress    :review-since  compare
j/k  move    Ctrl-U/D  half page    Ctrl-B/F  full page
Ctrl-E/Y  scroll    gt/gm/gb  align top/center/bottom
gg/G  first/last    15G or :15  line 15    :o15  old line 15
Counts work with motions, for example 3j, 2]c or 4]f
[c ]c  hunks    [f ]f  files    Tab / Shift-Tab  unreviewed
/  search code    n/N  next/previous    ← →  pan
F3 tree    F4 comments    F5 commits    Ctrl-W j/k cycle panels
;p files   ;f focus   ;s commits   ;n relative numbers   ;c comment
f  sidebar    Ctrl-W h/l  change side
Tree: / find    n/N next/previous    o/O expand/collapse all
Tree: i/e include/exclude regex    I/E clear filter
Enter  expand gap    Space  fold file    &  full context
{ }  less/more context    t  layout    T  auto layout
w  wrap    W  word highlights    B  blame    gf  open source
Review
u  revert hunk (unstage in staged review)    U  undo last revert
r  mark file and advance    R  mark hunk    H  hide reviewed
p  filter paths    A  annotated files    a  show/hide agent notes
c  comment    v then c  range    C  file    S  review
e  edit    d  delete    x  resolve/reopen    [m ]m  comments
@  comments    s  overview    y  copy Markdown    P  preview
Y  copy comment    v then y  copy lines    paste  draft comment
:summary  pending comments    :stage  stage reviewed changes
:set wrap!   :set relativenumber!   :set worddiff!   :generated
:set commits!   :set comments!   :set minimal!   :theme   :vim
:w  save review    :e  refresh    :clearc  clear comments
L  file history    l  commits    Ctrl-R  refresh    q  leave
:review BASE...HEAD    :review-export PATH.md or PATH.json
:reviews  saved reviews    :review-commits BASE..HEAD"""


def fuzzy_score(query, path):
    folded = path
    if not any(char.isupper() for char in query):
        folded, query = path.casefold(), query.casefold()
    start = 0
    score = 0
    for char in query:
        pos = folded.find(char, start)
        if pos < 0:
            return None
        score += (8 if not pos or folded[pos - 1] in "/_-." else 0) + (5 if pos == start else 0)
        start = pos + 1
    return -score, start, len(path)


@dataclass
class Menu:
    title: str
    items: list
    action: str = ""
    query: str = ""
    selected: int = 0
    searchable: bool = False
    chosen: set = field(default_factory=set)

    def matches(self):
        if not self.query:
            return self.items
        if self.action == "files":
            matches = [
                (score, item) for item in self.items if (score := fuzzy_score(self.query, item[0])) is not None
            ]
            return [item for _, item in sorted(matches)]
        return [item for item in self.items if self.query.casefold() in item[0].casefold()]


def prepare(root, target, buffers):
    comparison = repository.compare(root, target, buffers)
    return ReviewStore(root, comparison)


class Review:
    def __init__(self, editor):
        self.editor = editor
        self.mapping = InputEngine(keymaps=editor.config.keymaps)
        self.root = editor.git.root
        self.worker = ThreadPoolExecutor(max_workers=3, thread_name_prefix="parabola-review")
        self.active = False
        self._store: ReviewStore | None = None
        self.request = None
        self.loading = {}
        self.cache = OrderedDict()
        self.blames = {}
        self.path = ""
        self.index = 0
        self.side = "new"
        self.focus = "diff"
        self.selection = None
        self.menu = self.draft = self.scan = self.restore = None
        self.composer = None
        self.prefix = self.prompt = self.query = ""
        self.search = self.matches = None
        self.query_text = ""
        self.highlight = False
        self.message = self.last_message = ""
        options = editor.config.review
        self.sidebar = self.agents = True
        self.annotated = self.blame = False
        self.hide = not options.show_reviewed
        self.wrap = options.wrap
        self.words = options.word_diff
        self.exclude = self.filter = ""
        self.excluded = self.included = None
        self.regex_mode = False
        self.single = options.single_file
        self.relative = options.relative_line_numbers
        self.generated = options.collapse_generated
        self.show_comments = options.show_comments
        self.show_commits = options.show_commits
        self.vim = options.vim_comments
        self.minimal = options.minimal
        self.ignore = options.use_ignore_file
        self.untracked = options.include_untracked
        self.ignored = set()
        self.theme_preview = None
        self.comment_index = self.commit_index = 0
        self.navigator = []
        self.chosen_commits = set()
        self.count = self.tree_query = ""
        self.pending_line = None
        self.style = "auto"
        self.width, self.height = 100, 20
        self.context = 3
        self.layout = Layout(72, "unified", 3, False, False)
        self.left = self.tree_index = self.screen_row = 0
        self.folded = set()
        self.full = set()
        self.expanded = defaultdict(set)
        self.directories = set()
        self.visible = []
        self.by_file = defaultdict(list)
        self.parents = []
        self.reverts = deque(maxlen=30)
        self.pending_undos: list[HunkEdit] = []
        self.unresolved = False
        self.watch = False
        self.watching = None
        self.next_check = 0
        self.tree_cache = None
        self.summary = ""

    @property
    def ready(self):
        return self._store is not None

    @property
    def store(self) -> ReviewStore:
        if self._store is None:
            raise ValueError("Open a comparison first")
        return self._store

    @property
    def comparison(self) -> repository.Comparison:
        return self.store.comparison

    def close(self):
        self.end_draft()
        if self.active:
            self.save()
        self.worker.shutdown(wait=False, cancel_futures=True)

    def save(self):
        if not self.ready:
            return
        side, line = self.row().address(self.side)
        if self.path:
            side, line, index = self.restore or (side, line, self.index)
            self.store.position = {
                "path": self.path,
                "index": index,
                "side": side,
                "line": line,
                "style": self.style,
                "sidebar": self.sidebar,
            }
        try:
            self.store.save()
        except (ValueError, OSError) as error:
            self.message = f"Review not saved: {error}"
            self.editor.status = self.message
            return False
        return True

    def leave(self):
        if self.request:
            self.request[1].cancel()
            self.request = None
        self.save()
        self.active = False
        self.watching = None
        self.end_draft()
        self.menu = self.scan = self.selection = None
        self.prompt = self.prefix = self.count = ""
        self.pending_line = None
        self.editor.input.reset()
        self.mapping.reset()

    def submit(self, kind, func, *args):
        if self.request:
            self.request[1].cancel()
        self.pending_undos.clear()
        self.request = kind, self.worker.submit(func, self.root, *args)
        self.message = ""
        self.menu = self.scan = self.selection = None

    def buffers_for(self, target):
        buffers = {}
        if target in ("working", "unstaged") or target.endswith(" --working"):
            for buffer in self.editor._buffers.values():
                name = self.editor.git.name(buffer.path_key)
                doc = buffer.document
                if name and doc.dirty:
                    buffers[name] = doc.text + doc.final_ending
        return buffers

    def open(self, target, *, kind="open"):
        self.watching = None
        if self.ready and not self.store.error and self.save() is False:
            return
        self.submit(kind, prepare, target, self.buffers_for(target))

    def execute(self, command):
        try:
            return review_commands.execute(self, command)
        except repository.GIT_ERRORS as error:
            self.message = str(error)
            return True

    def command(self, name, args):
        self.active = True
        self.message = ""
        if name == "review" and not args:
            self.submit("branches", repository.branches)
        elif name == "review":
            self.open(args)
        elif name == "review-commit" and args:
            self.open("commit " + args)
        elif name == "review-commits":
            self.open(args, kind="commits") if args else self.commits()
        elif name == "reviews":
            self.submit("saved", saved_reviews)
        elif not self.ready:
            self.message = "Open a branch review first"
        elif name == "review-stage":
            self.stage_menu()
        elif name == "review-summary":
            self.summary_menu()
        elif name == "review-revert-hunk":
            self.revert_hunk()
        elif name == "review-undo":
            self.undo_revert()
        elif name == "review-checkpoint":
            self.checkpoint()
        elif name == "review-since":
            self.since()
        elif name == "review-files":
            self.file_picker()
        elif name == "review-focus":
            self.single = not self.single
        elif name == "review-scope":
            self.scopes()
        elif name == "review-refresh":
            self.open(self.comparison.target, kind="refresh")
        elif name == "review-watch":
            if self.comparison.pinned:
                self.message = "This comparison is pinned. Use Ctrl-R to refresh."
            else:
                self.watch = not self.watch
                self.watching = None
                self.next_check = 0
                self.message = "Watching for changes" if self.watch else "Watch off"
        elif name == "review-history":
            self.file_history()
        elif name == "review-preview":
            self.preview()
        elif name == "review-list":
            self.comments()
        elif name == "review-export" and args:
            path = self.editor.cwd / Path(args).expanduser()
            with path.open("x", encoding="utf-8") as stream:
                stream.write(self.store.export(path.suffix.lower() == ".json"))
            self.message = f"Exported review to {path}"
        elif name == "review-note":
            self.source_note()
        else:
            self.message = "Usage: :review-commit SHA or :review-export PATH"

    def check_tips(self):
        if (
            not self.watch
            or not self.ready
            or self.request
            or self.menu
            or self.draft
            or self.prompt
            or self.selection
            or self.scan
            or self.prefix
        ):
            return
        now = monotonic()
        if self.watching is None and now >= self.next_check:
            target = self.comparison.target
            if self.comparison.local:
                self.watching = self.worker.submit(repository.compare, self.root, target, self.buffers_for(target))
            else:
                self.watching = self.worker.submit(repository.tips, self.root, target)
            self.next_check = now + 2
        elif self.watching and self.watching.done():
            future, self.watching = self.watching, None
            try:
                result = future.result()
                if self.comparison.local:
                    if result.branch != self.comparison.branch:
                        self.watch = False
                        self.message = "Checkout changed. Watch paused. Use Ctrl-R to refresh."
                        return
                    changed = result != self.comparison
                else:
                    changed = result != (self.comparison.start, self.comparison.head)
                if changed:
                    self.open(self.comparison.target, kind="refresh")
            except repository.GIT_ERRORS as error:
                self.watch = False
                self.message = f"Watch paused: {error}"

    def poll(self):
        mapped = self.mapping.flush_mapping("review", monotonic())
        if mapped:
            try:
                self.apply_mapping(*mapped)
            except (OSError, ValueError, RuntimeError) as error:
                self.message = str(error)
            if not self.active:
                return
        self.check_tips()
        if self.request and self.request[1].done():
            kind, future = self.request
            self.request = None
            undos, self.pending_undos = self.pending_undos, []
            try:
                result = future.result()
                if kind == "branches":
                    heads, self.bases = result
                    items = [(ref, ref) for ref in heads] + [
                        ("Working tree · includes unsaved buffers", ("open", "working")),
                        ("Staged changes", ("open", "staged")),
                        ("Unstaged changes · compare with index", ("open", "unstaged")),
                        (f"{heads[0]} + working tree · choose base", ("local", heads[0])),
                    ]
                    self.menu = Menu("Feature branch", items, "head", searchable=True)
                elif kind == "saved":
                    self.menu = Menu(
                        "Saved reviews", [(f"{t}  ·  {n} comments", t) for t, n in result], "open", searchable=True
                    )
                elif kind == "history":
                    self.commits(result)
                else:
                    if kind in ("delta", "selection", "revert"):
                        if result.comparison.target != self.comparison.target:
                            self.parents.append((kind, self.comparison.target))
                    elif kind == "back":
                        origin, _ = self.parents.pop()
                        if origin == "selection":
                            kind = "commits"
                    elif kind not in ("refresh", "undo", "stage"):
                        self.parents.clear()
                    self.install(result)
                    if kind == "stage" and not self.message:
                        self.message = "Staged reviewed files"
                    if kind in ("revert", "undo") and not self.message:
                        action = "Hunk unstaged" if self.comparison.target == "staged" else "Hunk reverted"
                        self.message = f"{action} · U to undo" if kind == "revert" else "Hunk restored"
                        if undos and self.apply_revert(undos[0], undo=True):
                            self.pending_undos = undos[1:]
                    if kind == "since":
                        if self.store.checkpoint == self.comparison.head:
                            self.message = "No new commits since checkpoint"
                        else:
                            self.open(self.store.checkpoint + ".." + self.comparison.head, kind="delta")
                    elif kind == "commits":
                        self.commits()
            except repository.GIT_ERRORS as error:
                self.message = str(error)
        for path, future in list(self.loading.items()):
            if future.done():
                del self.loading[path]
                self.cache[path] = future.result()
                if path == self.path and self.restore:
                    self.relocate(*self.restore)
                    self.restore = None
                while len(self.cache) > max(16, self.height // 2 + 2):
                    oldest = next(iter(self.cache))
                    if oldest == self.path:
                        self.cache.move_to_end(oldest)
                    else:
                        self.cache.popitem(last=False)
        for (path, side), future in list(self.blames.items()):
            if future.done():
                del self.blames[path, side]
                try:
                    authors = future.result()
                except repository.GIT_ERRORS as error:
                    authors = []
                    self.message = str(error)
                if path in self.cache:
                    self.cache[path].blame[side] = authors
        if self.pending_line and self.path in self.cache:
            self.goto_line(*self.pending_line)
        if self.scan:
            self.continue_scan()
        elif self.highlight and self.matches and not self.matches.complete and not self.request:
            self.index_matches()

    def index_matches(self):
        try:
            if self.matches:
                self.matches.index(self)
        except TimeoutError:
            self.matches = self.search = self.scan = None
            self.highlight = False
            self.message = "Search pattern timed out"

    def install(self, store):
        comparison = store.comparison
        for future in [*self.loading.values(), *self.blames.values()]:
            future.cancel()
        self.cache.clear()
        self.loading.clear()
        self.blames.clear()
        refreshing = self.ready and self.comparison.storage_key == comparison.storage_key
        previous_files = self.comparison.files if refreshing else {}
        self._store = store
        store.types = self.editor.config.review.comment_types
        rules = self.root / ".tuicrignore"
        self.ignored = set()
        if rules.is_file() and not rules.is_symlink():
            spec = ignore_spec(rules)
            self.ignored = {p for p in comparison.files if spec.match_file(p)}
        self.chosen_commits.intersection_update(oid for oid, _ in comparison.commits)
        self.commit_index = min(self.commit_index, max(0, len(comparison.commits) - 1))
        self.pending_line = None
        if not refreshing:
            self.comment_index = self.commit_index = 0
            self.chosen_commits.clear()
            self.tree_query = ""
            self.watch = False
            self.folded = {path for path, file in comparison.files.items() if self.generated and file.generated}
            self.full.clear()
            self.directories.clear()
            self.hide = not self.editor.config.review.show_reviewed
            self.annotated = self.unresolved = self.highlight = False
            self.clear_filters()
            self.search = None
        elif self.generated:
            self.folded.update(
                path for path, file in comparison.files.items() if file.generated and path not in previous_files
            )
        self.expanded.clear()
        self.focus = "diff"
        self.path = ""
        self.index = self.screen_row = self.left = 0
        saved = store.position
        self.style = saved.get("style", "auto")
        self.sidebar = saved.get("sidebar", True)
        self.restore = None
        self.rebuild()
        if saved.get("path") in self.visible:
            self.path = saved["path"]
            if saved.get("line"):
                self.folded.discard(self.path)
            self.restore = saved["side"], saved["line"], saved["index"]
        self.message = store.error
        if self.path:
            self.rows(self.path)

    def clear_filters(self):
        self.filter = self.exclude = ""
        self.included = self.excluded = None

    def filter_or_search(self, prompt):
        if prompt == "Find file: ":
            self.tree_query = self.query
            self.tree_search(1)
            return
        try:
            pattern = (
                regex.compile(
                    self.query if self.regex_mode or self.focus == "tree" else regex.escape(self.query), regex.I
                )
                if self.query
                else None
            )
            if prompt == "/":
                self.search = pattern
                self.query_text = self.query
                self.highlight = pattern is not None
                self.matches = None
                self.find("search", 1)
                return
        except (regex.error, TimeoutError) as error:
            self.message = f"Invalid or slow pattern: {error}"
            return
        if prompt == "Exclude: ":
            self.exclude, self.excluded = self.query, pattern
        else:
            self.filter, self.included = self.query, pattern
        self.rebuild()

    def excluded_path(self, path):
        return (self.ignore and path in self.ignored) or (not self.untracked and path in self.comparison.untracked)

    def rebuild(self):
        self.tree_cache = self.matches = None
        self.scan = None
        self.selection = None
        self.by_file.clear()
        self.navigator = [n for n in self.store.comments if self.agents or n["author"] == "You"]
        self.comment_index = min(self.comment_index, max(0, len(self.navigator) - 1))
        if self.focus == "comments" and not self.navigator:
            self.focus = "diff"
        for note in self.navigator:
            if not note["outdated"]:
                self.by_file[note["path"]].append(note)
        unresolved = {n["path"] for n in self.store.comments if not n["resolved"]}
        self.eligible = {path: file for path, file in self.comparison.files.items() if not self.excluded_path(path)}
        paths = self.eligible
        if self.included or self.excluded:
            try:
                paths = [
                    p
                    for p in paths
                    if (not self.included or self.included.search(p, timeout=0.01))
                    and not (self.excluded and self.excluded.search(p, timeout=0.01))
                ]
            except TimeoutError:
                self.clear_filters()
                self.message = "Path pattern timed out"
        self.visible = [
            path
            for path in paths
            if (not self.hide or not self.store.reviewed(path))
            and (not self.annotated or self.by_file.get(path))
            and (not self.unresolved or path in unresolved)
        ]
        self.summary = self.stats()
        if self.path not in self.visible:
            self.jump(next(iter(self.visible), ""))

    def rows(self, path):
        if not path:
            return []
        if path in self.folded:
            return [Row("file")]
        if path not in self.cache:
            if path not in self.loading and len(self.loading) < 6:
                self.loading[path] = self.worker.submit(load_file, self.root, self.comparison.files[path])
            return [Row("file"), Row("loading", text="Loading diff…")]
        self.cache.move_to_end(path)
        return self.cache[path].project(
            self.layout, self.expanded[path], path in self.full, self.by_file.get(path, ())
        )

    def row(self):
        rows = self.rows(self.path)
        self.index = min(self.index, max(0, len(rows) - 1))
        return rows[self.index] if rows else Row("empty")

    def jump(self, path, index=0):
        self.restore = self.selection = self.pending_line = None
        self.path, self.index = path, index
        self.screen_row = self.left = 0
        if path:
            self.rows(path)

    def relocate(self, side, number, fallback=0):
        self.side = side
        self.index = fallback
        if number:
            self.index = next(
                (
                    i
                    for i, row in enumerate(self.rows(self.path))
                    if getattr(row, side) == number or side == "old" and row.peer <= number <= row.removed_to
                ),
                fallback,
            )
        self.row()

    def resize(self, width, height):
        self.width, self.height = width, height
        panel = (
            min(34, width // 4) if self.sidebar and width >= 76 and (not self.minimal or self.focus != "diff") else 0
        )
        available = max(1, width - panel - bool(panel))
        if self.focus != "diff" and not panel:
            panel = max(1, width - 1)
        mode = self.style
        if mode == "auto":
            mode = "split" if available >= 104 else "unified"
        if mode == "split" and available < 66:
            mode = "unified"
        layout = Layout(available, mode, self.context, self.wrap, self.blame)
        if layout != self.layout:
            self.matches = None
            current = self.row()
            side, number = current.address(self.side)
            if current.kind == "removed":
                side, number = "old", current.peer
            self.layout = layout
            self.relocate(side, number, self.index)
            if current.kind in ("hunk", "comment"):
                self.index = next(
                    (
                        i
                        for i, row in enumerate(self.rows(self.path))
                        if row.kind == current.kind and row.hunk == current.hunk and row.note == current.note
                    ),
                    self.index,
                )
        return panel

    def goto_line(self, side, number):
        self.pending_line = None
        if not self.path or number < 1:
            self.message = "Choose a file and a positive line number"
            return
        self.folded.discard(self.path)
        self.rows(self.path)
        if self.path not in self.cache:
            self.pending_line = side, number
            return
        if number > len(self.cache[self.path].lines(side)):
            self.message = f"No {side} line {number} in this file"
            return
        if side == "old" and self.layout.mode == "collapsed":
            self.style = "unified"
            self.resize(self.width, self.height)
        if not any(getattr(row, side) == number for row in self.rows(self.path)):
            self.full.add(self.path)
        self.matches = self.restore = None
        self.focus = "diff"
        self.relocate(side, number)
        self.align("z")

    def align(self, where):
        self.screen_row = {"t": 0, "z": max(0, self.height // 2 - 1), "b": self.height - 1}[where]

    def scroll(self, amount):
        for _ in range(abs(amount)):
            if amount > 0:
                if self.screen_row <= 1:
                    self.move(1)
                self.screen_row = max(0, self.screen_row - 1)
            else:
                if self.screen_row >= self.height - 1:
                    self.move(-1)
                self.screen_row = min(self.height - 1, self.screen_row + 1)

    def step(self, path, i, direction):
        rows = self.rows(path)
        if 0 <= i + direction < len(rows):
            return path, i + direction
        if self.single or not path or (direction > 0 and path in self.loading):
            return None
        nxt = self.visible.index(path) + direction
        if 0 <= nxt < len(self.visible):
            path = self.visible[nxt]
            return path, 0 if direction > 0 else len(self.rows(path)) - 1
        return None

    def move(self, amount):
        direction = 1 if amount > 0 else -1
        for _ in range(abs(amount)):
            nxt = self.step(self.path, self.index, direction)
            if not nxt or self.selection and nxt[0] != self.path:
                break
            self.path, self.index = nxt
            self.restore = None
            if direction < 0 and self.path in self.loading:
                self.restore = ("new", 0, 2**31)
                break
            self.screen_row = max(0, min(self.height - 1, self.screen_row + direction))
        if self.path:
            row = self.row()
            if self.layout.mode == "unified" and row.kind == "context":
                self.side = "new"
            if row.old or row.new:
                self.side = row.address(self.side)[0]

    def next_file(self, direction, unreviewed=False, count=1):
        if not self.visible:
            return
        start = self.visible.index(self.path)
        choices = [
            self.visible[(start + direction * step) % len(self.visible)] for step in range(1, len(self.visible) + 1)
        ]
        if unreviewed:
            choices = [path for path in choices if not self.store.reviewed(path)]
        if choices:
            self.jump(choices[(count - 1) % len(choices)])
        else:
            self.message = "All visible files reviewed"

    def find(self, kind, direction, count=1):
        if not self.path or (kind == "search" and not self.search):
            return
        self.scan = kind, direction, self.visible.index(self.path), 0, self.index, count
        self.continue_scan()

    def continue_scan(self):
        if not self.scan:
            return
        kind, direction, start, step, origin, count = self.scan
        if kind == "search":
            self.highlight = True
            paths = [self.path] if self.single else self.visible
            if not self.matches or self.matches.paths != paths or self.matches.layout != self.layout:
                self.matches = Matches(self)
            self.index_matches()
            if self.matches and self.matches.navigate(self, direction, count):
                self.scan = None
            return
        while step <= (1 if self.single else len(self.visible)):
            path = self.path if self.single else self.visible[(start + step * direction) % len(self.visible)]
            rows = self.rows(path)
            if rows[-1].kind == "loading":
                self.scan = kind, direction, start, step, origin, count
                return
            indices = range(len(rows)) if direction > 0 else reversed(range(len(rows)))
            for i in indices:
                if step == 0 and (i - origin) * direction <= 0:
                    continue
                row = rows[i]
                hit = row.kind == "hunk" if kind == "hunk" else row.note and row.note != rows[i - 1].note
                if hit:
                    count -= 1
                    if not count:
                        self.jump(path, i)
                        self.focus = "diff"
                        self.screen_row = min(3, self.height // 3)
                        self.scan = None
                        return
            step += 1
        self.scan = None
        self.message = "No match in visible diff"

    def tree(self):
        if self.tree_cache is None:
            self.tree_cache = self.build_tree()
        entries = self.tree_cache
        if self.focus != "tree":
            self.tree_index = next(
                (
                    i
                    for i, (_, name, directory) in enumerate(entries)
                    if name == self.path
                    or directory
                    and name in self.directories
                    and self.path.startswith(name + "/")
                ),
                0,
            )
        self.tree_index = min(self.tree_index, max(0, len(entries) - 1))
        return entries

    def build_tree(self):
        progress = Counter()
        total = Counter()
        for path in self.visible:
            for directory in Path(path).parents:
                total[str(directory)] += 1
                progress[str(directory)] += self.store.reviewed(path)
        entries = []
        seen = set()
        for path in self.visible:
            parents = Path(path).parents[:-1]
            for depth, parent in enumerate(reversed(parents)):
                name = str(parent)
                if name not in seen:
                    seen.add(name)
                    icon = "▸" if name in self.directories else "▾"
                    entries.append(
                        (f"{'  ' * depth}{icon} {parent.name}  {progress[name]}/{total[name]}", name, True)
                    )
                if name in self.directories:
                    break
            else:
                depth = len(parents)
                file = self.comparison.files[path]
                count = len(self.by_file.get(path, ()))
                badge = "✓" if self.store.reviewed(path) else file.status
                suffix = f"  ●{count}" if count else ""
                entries.append((f"{'  ' * depth}{badge} {Path(path).name}{suffix}", path, False))
        return entries

    def focus_section(self, name):
        if self.focus == name:
            self.focus = "diff"
            return
        if name == "comments":
            if not self.navigator:
                self.message = "No comments"
                return
            self.show_comments = True
        elif name == "commits":
            if not self.comparison.commits:
                self.message = "No commits in this comparison"
                return
            self.show_commits = True
        self.sidebar = True
        self.focus = name
        self.selection = None

    def panel_key(self, key, count):
        notes = self.focus == "comments"
        items = self.navigator if notes else self.comparison.commits
        if not items or key in ("q", "<Esc>"):
            self.focus = "diff"
            return
        field = "comment_index" if notes else "commit_index"
        index = getattr(self, field)
        if key in UP + DOWN:
            index = (index + (count if key in DOWN else -count)) % len(items)
        elif key in ("g", "G"):
            index = 0 if key == "g" else len(items) - 1
        elif key in ("<CR>", "<Right>"):
            self.focus = "diff"
            if notes:
                self.show_note(items[index])
            else:
                selected = [oid for oid, _ in reversed(items) if oid in self.chosen_commits] or [items[index][0]]
                self.open("commits " + " ".join(selected), kind="selection")
        elif notes and key in ("x", "e", "d", "Y"):
            self.note_action(items[index], key)
        elif not notes and key == " ":
            self.chosen_commits.symmetric_difference_update([items[index][0]])
            index = min(index + 1, len(items) - 1)
        setattr(self, field, index)

    def tree_search(self, direction):
        if not self.tree_query or not self.visible:
            return
        entries = self.tree()
        current = entries[self.tree_index][1]
        start = next((i for i, name in enumerate(self.visible) if name == current), -1 if direction > 0 else 0)
        for step in range(1, len(self.visible) + 1):
            name = self.visible[(start + step * direction) % len(self.visible)]
            if self.tree_query.casefold() in name.casefold():
                self.directories.difference_update(str(p) for p in Path(name).parents)
                self.tree_cache = None
                self.tree_index = next(i for i, item in enumerate(self.tree()) if item[1] == name)
                self.message = display_path(name)
                return
        self.message = "No matching file paths"

    def tree_key(self, key, count=1):
        if key in ("o", "O"):
            self.directories = (
                set() if key == "o" else {str(p) for name in self.visible for p in Path(name).parents[:-1]}
            )
            self.tree_cache = None
            self.tree_index = 0
            return
        if key in ("i", "e", "/"):
            self.prompt = {"i": "Include: ", "e": "Exclude: ", "/": "Find file: "}[key]
            self.query = {"i": self.filter, "e": self.exclude, "/": ""}[key]
            return
        if key in ("I", "E"):
            if key == "I":
                self.filter, self.included = "", None
            else:
                self.exclude, self.excluded = "", None
            self.rebuild()
            return
        if key in ("n", "N"):
            self.tree_search(1 if key == "n" else -1)
            return
        entries = self.tree()
        if not entries:
            self.focus = "diff"
            return
        if key in UP + DOWN:
            self.tree_index = (self.tree_index + (count if key in DOWN else -count)) % len(entries)
        _, name, directory = entries[self.tree_index]
        if key in ("<CR>", " ", "<Left>", "<Right>") and directory:
            self.directories.symmetric_difference_update([name])
            self.tree_cache = None
        elif not directory:
            self.jump(name)
            if key in ("<CR>", "<Right>"):
                self.focus = "diff"
            elif key == " ":
                self.folded.symmetric_difference_update([name])
            elif key == "r":
                self.mark(False)
                self.focus = "diff"

    def mark(self, hunk):
        if not self.path:
            return
        if hunk:
            number = self.row().hunk
            if not number:
                self.message = "Move to a hunk first"
                return
            self.store.mark(self.path, number, self.cache[self.path].count)
        else:
            self.store.mark(self.path)
        if self.store.reviewed(self.path):
            self.next_file(1, True)
        self.rebuild()
        self.save()

    def stage_menu(self):
        if not self.comparison.local or self.comparison.target == "staged":
            self.message = "Stage reviewed files from a working or unstaged review"
            return
        names = sorted(p for p in self.comparison.unstaged if self.store.reviewed(p) and p in self.eligible)
        if not names:
            self.message = "No reviewed files with unstaged changes"
            return
        self.menu = Menu(
            f"Stage {len(names)} reviewed files? · all changes in these paths",
            [(display_path(p), p) for p in names],
            "stage",
        )

    def stage_files(self, names):
        if not self.save():
            return
        for buffer in self.editor._buffers.values():
            if buffer.document.dirty and self.editor.git.name(buffer.path_key) in names:
                self.message = "Save reviewed buffers and refresh before staging"
                return
        try:
            repository.stage_reviewed(self.root, self.comparison, names)
        except repository.GIT_ERRORS as error:
            self.message = str(error)
            return
        self.editor.git.refresh()
        self.open(self.comparison.target, kind="stage")

    def confirm_clear(self, marks):
        title = "Clear all comments and progress?" if marks else "Clear all comments?"
        self.menu = Menu(title, [("Cancel", None), ("Clear", marks)], "clear")

    def clear_feedback(self, marks):
        if not self.save():
            return
        previous = self.store.comments, self.store.marks
        self.store.comments = []
        if marks:
            self.store.marks = {}
        if not self.save():
            self.store.comments, self.store.marks = previous
        self.rebuild()
        self.row()

    def revert_hunk(self):
        row = self.row()
        if self.focus != "diff" or not row.hunk or row.note:
            self.message = "Move to a change with [c or ]c first"
            return
        try:
            edit = HunkEdit.plan(
                self.editor, self.comparison, self.comparison.files[self.path], self.cache[self.path].diff, row.hunk
            )
        except repository.GIT_ERRORS as error:
            self.message = str(error)
            return
        self.selection = None
        self.menu = Menu(
            f"{edit.action}? · {display_path(self.path)} · hunk {row.hunk}",
            [("Cancel", None), (edit.action, edit)],
            "revert",
        )

    def undo_revert(self):
        # A branch revert switches to a local comparison. Bind rapid U
        # presses to the actual inverses before the refresh changes the view.
        scope = self.comparison
        if self.request:
            if self.request[0] == "revert":
                scope = self.reverts[-1]
            elif self.request[0] != "undo":
                return
        for edit in reversed(self.reverts):
            if (edit.target, edit.branch) != (scope.target, scope.branch):
                continue
            if not self.request:
                self.apply_revert(edit, undo=True)
                return
            if edit not in self.pending_undos:
                self.pending_undos.append(edit)
                return
        self.message = "No hunk revert to undo in this review"

    def apply_revert(self, edit, *, undo=False):
        if not self.save():
            return
        try:
            inverse = edit.apply(self.editor)
        except repository.GIT_ERRORS as error:
            self.message = str(error)
            return
        if undo:
            self.reverts.remove(edit)
        else:
            self.reverts.append(inverse)
        self.open(edit.target, kind="undo" if undo else "revert")
        return True

    def checkpoint(self):
        if self.comparison.local or self.comparison.pinned:
            self.message = "Set a checkpoint on a branch review"
            return
        previous = self.store.checkpoint
        self.store.checkpoint = self.comparison.head
        if self.save():
            self.message = "Reviewed through " + self.store.checkpoint[:12]
        else:
            self.store.checkpoint = previous

    def since(self):
        if self.comparison.local or self.comparison.pinned:
            self.message = "Open the branch comparison to review changes since its checkpoint"
            return
        # Resolve both tips again, even when resuming a paused review.
        self.open(self.comparison.target, kind="since")

    def scopes(self):
        files = self.eligible
        pending = {n["path"] for n in self.store.comments if not n["resolved"]}
        choices = [
            (f"Entire comparison   {len(files)} files", "all"),
            (f"Remaining unreviewed   {sum(not self.store.reviewed(p) for p in files)} files", "remaining"),
            (f"Files with unresolved comments   {len(pending & files.keys())} files", "unresolved"),
        ]
        if not self.comparison.local and not self.comparison.pinned:
            choices.insert(1, ("Changes since checkpoint " + self.store.checkpoint[:12], "since"))
            choices.append(("Set checkpoint at " + self.comparison.head[:12], "checkpoint"))
        if self.comparison.commits:
            choices.append(("Select commits", "commits"))
        self.menu = Menu("Review scope", choices, "scope")

    def scope(self, value):
        if value == "since":
            self.since()
        elif value == "checkpoint":
            self.checkpoint()
        elif value == "commits":
            self.commits()
        else:
            self.single = False
            self.hide = value == "remaining"
            self.unresolved = value == "unresolved"
            self.clear_filters()
            self.annotated = False
            self.rebuild()

    def commits(self, entries=None):
        if entries is None:
            if not self.ready:
                self.message = "Use :review-commits BASE..HEAD"
                return
            entries = self.comparison.commits
        self.menu = Menu(
            "Commits", [(f"{oid[:10]}  {subject}", oid) for oid, subject in entries], "commit", searchable=True
        )

    def file_history(self):
        if self.path:
            file = self.comparison.files[self.path]
            revision = self.comparison.base if file.status == "D" else self.comparison.tip or self.comparison.head
            if revision.startswith(("selection:", "working:", "index:")):
                self.message = "No committed history for this snapshot"
                return
            self.submit("history", repository.history, revision, self.path)

    def preview(self):
        self.menu = Menu("Markdown preview", [(line, None) for line in self.store.export().splitlines()])

    def theme_menu(self, name):
        directory = self.editor.config.theme_directory
        if name:
            self.editor._apply_theme(load_theme(name, directory))
            self.message = self.editor.status
            return
        names = available_theme_names(directory)
        current = self.editor.theme["name"]
        self.menu = Menu(
            "Review theme",
            [(n, n) for n in names],
            "theme",
            searchable=True,
            selected=names.index(current) if current in names else 0,
        )

    def messages(self):
        import textwrap

        lines = [
            part
            for paragraph in (self.last_message or "No messages").splitlines()
            for part in textwrap.wrap(paragraph, max(1, self.width - 1)) or [""]
        ]
        self.menu = Menu("Review messages", [(line, None) for line in lines])

    def help_menu(self):
        self.menu = Menu("Review keys", [(text, None) for text in HELP.splitlines()], "help")

    def summary_menu(self):
        items = [(comment_label(n), n) for n in self.navigator if not n["resolved"]]
        self.menu = Menu(f"Pending comments · {len(items)}", items, "summary")

    def comments(self, overview=False):
        items: list[tuple[str, tuple | None]] = []
        if overview:
            files = self.eligible
            items = [(self.comparison.target, None), (self.stats(), None)]
            items.extend((f"{oid[:10]}  {subject}", None) for oid, subject in self.comparison.commits)
            items += [("Unreviewed", None)] + [(p, ("file", p)) for p in files if not self.store.reviewed(p)]
            items.append(("Comments", None))
        for note in self.store.comments:
            state = "outdated" if note["outdated"] else "resolved" if note["resolved"] else note["type"]
            items.append((f"[{state}] {location(note)}  {note['text'].splitlines()[0]}", ("note", note)))
        self.menu = Menu("Overview" if overview else "Comments", items, "jump", searchable=True)

    def show_note(self, note):
        if note["outdated"] or note["path"] not in self.eligible:
            lines = note["text"].splitlines()
            if "replacement" in note:
                lines.extend(note["replacement"].split("\n"))
            self.menu = Menu(location(note), [(line, note) for line in lines], "note")
            return
        path = note["path"]
        self.hide = self.annotated = self.unresolved = False
        self.agents = True
        self.clear_filters()
        self.rebuild()
        self.folded.discard(path)
        self.full.add(path)
        if note["side"] == "old" and self.layout.mode == "collapsed":
            self.style = "unified"
            self.resize(self.width, self.height)
        self.jump(path)
        point = note["side"], note["end"], 0
        if path in self.cache:
            self.relocate(*point)
        else:
            self.restore = point
        self.focus = "diff"
        self.screen_row = 2

    def file_picker(self):
        self.menu = Menu("Changed files", [(display_path(p), p) for p in self.visible], "files", searchable=True)
        if self.path:
            self.menu.selected = self.visible.index(self.path)

    def menu_key(self, key):
        menu = self.menu
        assert menu is not None
        items = menu.matches()
        if menu.action == "help":
            if key == "?":
                self.menu = None
                return
            if not menu.searchable and key == "/":
                menu.searchable = True
                menu.query = ""
                menu.selected = 0
                return
            if menu.searchable and key in ("<CR>", "<Esc>"):
                menu.searchable = False
                if key == "<Esc>":
                    menu.query = ""
                return
            if not menu.searchable and key in ("n", "N") and items:
                menu.selected = (menu.selected + (1 if key == "n" else -1)) % len(items)
                return
        if menu.searchable and key == "<C-u>":
            menu.query = ""
            menu.selected = 0
            return
        if menu.action == "stage" and key in ("y", "n", "<CR>"):
            if key != "<CR>":
                self.menu = None
                if key == "y":
                    self.stage_files([name for _, name in menu.items])
            return
        if menu.action in ("revert", "clear") and key in ("y", "n", "Y", "N"):
            menu.selected = int(key.lower() == "y")
            key = "<CR>"
        if key in ("<Esc>", "<C-c>") or not menu.searchable and key == "q":
            self.menu = None
            if menu.action in ("head", "base", "local", "open") and not self.ready:
                self.leave()
            return
        if not menu.searchable and key in ("g", "G"):
            menu.selected = 0 if key == "g" else max(0, len(items) - 1)
            return
        if key in ("<C-b>", "<C-f>", "<PageUp>", "<PageDown>"):
            delta = self.height * (1 if key in ("<C-f>", "<PageDown>") else -1)
            menu.selected = max(0, min(len(items) - 1, menu.selected + delta))
            return
        if key in ("<C-u>", "<C-d>", "<Up>", "<Down>", "<C-p>", "<C-n>") or (
            not menu.searchable and key in ("j", "k")
        ):
            delta = max(1, self.height // 2) if key in ("<C-u>", "<C-d>") else 1
            menu.selected = max(
                0, min(len(items) - 1, menu.selected + (delta if key in DOWN + ("<C-d>",) else -delta))
            )
            return
        if menu.action == "commit" and key in (" ", "<Tab>") and items:
            menu.chosen.symmetric_difference_update([items[menu.selected][1]])
            menu.selected = min(len(items) - 1, menu.selected + 1)
            return
        if menu.searchable and (len(key) == 1 or key == "<BS>"):
            menu.query = menu.query[:-1] if key == "<BS>" else menu.query + key
            menu.selected = 0
            return
        if not items and key == "<CR>" and menu.action in ("head", "base", "local") and menu.query:
            value = menu.query
        elif items:
            value = items[menu.selected][1]
        else:
            return
        if menu.action == "jump" and value and value[0] == "note" and key == "<C-e>":
            self.note_action(value[1], "e")
            return
        if menu.action in ("note", "summary") and key in ("d", "e", "x", "Y"):
            self.note_action(value, key)
            return
        if key != "<CR>":
            return
        self.menu = None
        if menu.action == "theme":
            self.theme_menu(value)
        elif menu.action == "summary":
            self.show_note(value)
        elif menu.action == "files":
            self.jump(value)
            self.focus = "diff"
        elif menu.action == "scope":
            self.scope(value)
        elif menu.action == "head":
            action, self.feature = value if isinstance(value, tuple) else ("base", value)
            if action == "open":
                self.open(self.feature)
                return
            bases = [base for base in self.bases if base != self.feature]
            label = self.feature + (" + working tree" if action == "local" else "")
            self.menu = Menu(f"Base for {label}", [(base, base) for base in bases], action, searchable=True)
        elif menu.action == "local":
            self.open(value + " --working")
        elif menu.action == "base":
            self.open(value + "..." + self.feature)
        elif menu.action == "open":
            self.open(value)
        elif menu.action == "commit":
            ids = [oid for _, oid in reversed(menu.items) if oid in menu.chosen] or [value]
            self.open("commits " + " ".join(ids), kind="selection")
        elif menu.action == "clear" and value is not None:
            self.clear_feedback(value)
        elif menu.action == "revert" and value:
            self.apply_revert(value)
        elif menu.action == "delete" and value:
            self.store.comments.remove(value)
            self.changed()
        elif menu.action == "jump" and value:
            if value[0] == "note":
                self.show_note(value[1])
            else:
                self.hide = self.annotated = self.unresolved = False
                self.clear_filters()
                self.rebuild()
                self.jump(value[1])

    def changed(self):
        self.rebuild()
        self.row()
        self.save()

    def selected_note(self):
        row = self.row()
        side, line = row.address(self.side)
        for note in self.by_file.get(self.path, ()):
            if (
                note["id"] == row.note
                or (row.kind == "file" and not note["start"])
                or (line and note["side"] == side and note["start"] <= line <= note["end"])
            ):
                return note

    def note_action(self, note, key):
        if not note:
            self.message = "Move to a comment first"
            return
        if key == "Y":
            clipboard_text(note.get("replacement", note["text"]))
            self.message = "Copied comment"
            return
        self.menu = None
        if key == "d":
            self.menu = Menu("Delete comment?", [("Cancel", None), ("Delete", note)], "delete")
        elif key == "x":
            note["resolved"] = not note["resolved"]
            self.changed()
        else:
            self.begin(dict(note))

    def end_draft(self):
        if self.composer:
            self.composer.close()
        self.composer = self.draft = None

    def begin(self, note):
        from .review_draft import DraftEditor

        self.draft = note
        self.composer = DraftEditor(
            note.get("replacement", note["text"]), self.root, suggestion="replacement" in note, vim=self.vim
        )
        self.selection = None
        self.message = ""

    def comment(self, key):
        if key == "S":
            self.begin(self.store.new_note())
        elif self.path and (key == "C" or self.row().kind == "file"):
            self.begin(self.store.new_note(self.path))
        elif self.path:
            side, line = self.row().address(self.side)
            if not line or self.selection and self.selection[0] != side:
                self.message = "Select code on one side of the diff"
                return
            start, end = sorted((self.selection[1] if self.selection else line, line))
            self.begin(self.store.new_note(self.path, side, start, end))

    def paste_comment(self, key):
        self.comment("c")
        if self.draft:
            self.draft_key(key)

    def suggest(self):
        side, end = self.row().address(self.side)
        if not end or side != "new" or self.selection and self.selection[0] != "new":
            self.message = "Select lines on the new side to suggest a replacement"
            return
        start, end = sorted((self.selection[1] if self.selection else end, end))
        lines = self.cache[self.path].lines("new")[start - 1 : end]
        original = "\n".join(line.removesuffix("\n").removesuffix("\r") for line in lines)
        note = self.store.new_note(self.path, side, start, end)
        note.update(type="Suggestion", text="Suggested replacement", original=original, replacement=original)
        self.begin(note)

    def draft_key(self, key):
        note, composer = self.draft, self.composer
        assert note is not None and composer is not None
        if key == "<C-c>" or (not self.vim and key == "<Esc>"):
            self.end_draft()
            return
        if not self.vim:
            key = {
                "<CR>": "<C-s>",
                "<C-j>": "<CR>",
                "<S-CR>": "<CR>",
                "<C-a>": "<Home>",
                "<C-e>": "<End>",
                "<C-b>": "<Left>",
                "<C-f>": "<Right>",
                "<C-p>": "<Up>",
                "<C-n>": "<Down>",
            }.get(key, key)
        if (
            key == "<Esc>"
            and composer.mode == "normal"
            and not (composer.prompt or composer.input.operator or composer.input.prefix or composer.input.count)
        ):
            self.end_draft()
            return
        if key in ("<Tab>", "<S-Tab>") and "replacement" not in note:
            types = self.store.types
            delta = 1 if key == "<Tab>" else -1
            index = types.index(note["type"]) if note["type"] in types else (-1 if delta > 0 else 0)
            note["type"] = types[(index + delta) % len(types)]
            return
        if key != "<C-s>":
            composer.feed(key)
            if composer.result == "cancel":
                self.end_draft()
                return
            if composer.result != "save":
                self.message = composer.status
                return
            composer.result = None
        text = composer.document.text
        if len(text) > 65536:
            self.message = "Comment too long"
            return
        if "replacement" in note:
            if text == note["original"]:
                self.message = "Edit the selected code before saving a suggestion"
                return
            note["replacement"] = text
        elif text.strip():
            note["text"] = text.strip()
        else:
            self.message = "Comment cannot be empty"
            return
        for existing in self.store.comments:
            if existing["id"] == note["id"]:
                existing.update(note)
                break
        else:
            self.store.comments.append(note)
        self.end_draft()
        self.changed()

    def source_note(self):
        editor = self.editor
        path = editor.git.name(editor._buffer.path_key)
        if path not in self.eligible:
            raise ValueError("Current file is outside this review")
        file = self.comparison.files[path]
        if not file.modes[1].startswith("100") or (editor.document.dirty and not file.frozen):
            raise ValueError("Open an unchanged copy of the reviewed file")
        content = file.frozen or repository.read_blob(self.root, file.blobs[1])
        if content.text is None or (editor.document.text + editor.document.final_ending).replace("\r\n", "\n") != (
            content.text.replace("\r\n", "\n")
        ):
            raise ValueError("Buffer differs from the reviewed revision")
        line = editor.document.coordinates(editor.cursor)[0] + 1
        self.hide = self.annotated = self.unresolved = False
        self.clear_filters()
        self.rebuild()
        self.full.add(path)
        self.folded.discard(path)
        self.jump(path)
        if path in self.cache:
            self.relocate("new", line)
        else:
            self.restore = ("new", line, 0)
        self.begin(self.store.new_note(path, "new", line, line))

    def source(self):
        if self.path not in self.cache:
            self.message = "Expand the file and wait for the diff to load"
            return
        side, number = self.row().address(self.side)
        file = self.comparison.files[self.path]
        if file.status == "D":
            side = "old"
        name = file.source if side == "old" else file.path
        path = self.root / name
        lines = self.cache[self.path].lines(side)
        if not lines:
            self.message = "No source on this side"
            return
        expected = "".join(lines).replace("\r\n", "\n")
        buffer = next((b for b in self.editor._buffers.values() if b.path_key == path), None)
        if path.resolve() == path:
            if buffer and buffer.document.dirty:
                text = buffer.document.text + buffer.document.final_ending if file.frozen and side == "new" else None
            else:
                text = read_worktree(path).text
            if text is not None and text.replace("\r\n", "\n") == expected:
                from .project import Result

                self.leave()
                self.editor._open_result(Result(name, path, row=max(0, number - 1), column=0))
                return
        self.menu = Menu(
            f"{display_path(name)} · {side} snapshot · read only",
            [(f"{i:5}  {line.rstrip(chr(10))}", None) for i, line in enumerate(lines, 1)],
            selected=max(0, number - 1),
        )

    def apply_mapping(self, action, remaining):
        if isinstance(action, ExBinding):
            self.editor.execute(action.text)
        else:
            for key in action or ():
                if self.active:
                    self.handle_key(key)
        for key in remaining:
            if self.active:
                self.feed(key)

    def feed(self, key):
        if isinstance(key, Paste):
            self.mapping.reset()
        elif not (self.menu or self.prompt or self.draft or self.prefix or self.request):
            mapped = self.mapping.map_key(key, "review", monotonic())
            if mapped:
                self.apply_mapping(*mapped)
                return
        self.handle_key(key)

    def handle_key(self, key):
        if self.message:
            self.last_message = self.message
        self.message = ""
        if self.draft is not None:
            self.draft_key(key)
            return
        if isinstance(key, Paste):
            self.prefix = self.count = ""
            if self.prompt:
                self.query += key.text.replace("\n", " ")[:4096]
            elif self.menu and self.menu.searchable:
                self.menu.query += key.text[:4096]
                self.menu.selected = 0
            elif (
                not self.menu
                and self.ready
                and not self.request
                and self.focus == "diff"
                and self.row().address(self.side)[1]
            ):
                self.scan = None
                self.paste_comment(key)
            return
        if self.menu:
            self.menu_key(key)
            return
        if self.prompt:
            if key == "<Esc>":
                self.prompt = ""
            elif key == "<C-r>" and self.prompt != ":":
                self.regex_mode = not self.regex_mode
            elif key == "<C-u>":
                self.query = ""
            elif key == "<BS>":
                self.query = self.query[:-1]
            elif key == "<CR>":
                prompt, self.prompt = self.prompt, ""
                if prompt == ":":
                    self.editor.execute(self.query)
                else:
                    self.filter_or_search(prompt)
            elif len(key) == 1:
                self.query += key
            return
        self.scan = self.pending_line = None
        if self.ready and not self.request and key.isascii() and key.isdecimal() and not self.prefix:
            self.count = (self.count + key)[:6]
            return
        prefix, self.prefix = self.prefix, ""
        digits, self.count = self.count, ""
        count = min(10000, max(1, int(digits or "1")))
        if key in (" ", "<CR>", "&", "z", "t", "T", "{", "}"):
            self.matches = None
        if key == "<Esc>" and (self.selection or prefix or digits):
            self.selection = None
        elif key in ("q", "<Esc>") and self.focus in ("comments", "commits"):
            self.focus = "diff"
        elif key == "<Esc>" and self.highlight:
            self.highlight = False
        elif key == "<Esc>" and self.focus == "tree":
            self.focus = "diff"
        elif key in ("q", "<Esc>"):
            if self.request:
                self.request[1].cancel()
                self.request = None
                if not self.ready:
                    self.leave()
            elif self.parents:
                self.open(self.parents[-1][1], kind="back")
            else:
                self.leave()
        elif self.request:
            if key == "U":
                self.undo_revert()
            return
        elif key == ":":
            self.prompt, self.query = ":", ""
        elif key == "?":
            self.help_menu()
        elif not self.ready:
            return
        elif key in ("<F3>", "<F4>", "<F5>"):
            self.focus_section({"<F3>": "tree", "<F4>": "comments", "<F5>": "commits"}[key])
        elif key == ";" and not prefix:
            self.prefix = key
        elif prefix == ";" and key not in ("h", "j", "k", "l"):
            command = {
                "p": "review-files",
                "e": "sidebar",
                "f": "focus",
                "n": "set relativenumber!",
                "s": "set commits!",
                "c": "comment",
            }.get(key)
            if command == "sidebar":
                self.sidebar = not self.sidebar
                self.focus = "diff"
            elif command == "comment":
                self.comment("S")
            elif command:
                self.editor.execute(command)
        elif self.focus in ("comments", "commits") and key != "<C-w>" and not prefix:
            self.panel_key(key, count)
        elif prefix in ("[", "]"):
            direction = 1 if prefix == "]" else -1
            if key in ("f", "u"):
                self.next_file(direction, key == "u", count)
            elif key in ("c", "m"):
                self.find("hunk" if key == "c" else "comment", direction, count)
        elif prefix == "g":
            if key == "g" and self.visible:
                self.jump(self.path if self.single else self.visible[0])
            elif key == "f":
                self.source()
            elif key in ("t", "m", "b"):
                self.align("z" if key == "m" else key)
        elif prefix in ("<C-w>", ";"):
            if key in ("j", "k"):
                panels = ["tree"]
                if self.navigator:
                    panels.append("comments")
                if self.comparison.commits:
                    panels.append("commits")
                panels.append("diff")
                self.focus_section(panels[(panels.index(self.focus) + (1 if key == "j" else -1)) % len(panels)])
            elif key == "h" and (self.layout.mode != "split" or self.side == "old"):
                self.focus, self.sidebar = "tree", True
            elif key in ("h", "l"):
                self.side = "old" if key == "h" or self.focus == "tree" else "new"
                self.focus = "diff"
        elif key in ("[", "]", "g", "<C-w>"):
            self.prefix = key
            self.count = digits
        elif key == "f":
            self.sidebar = not self.sidebar
            self.focus = "diff"
        elif self.focus == "tree" and key in UP + DOWN + (
            "<CR>",
            " ",
            "<Left>",
            "<Right>",
            "r",
            "i",
            "e",
            "I",
            "E",
            "o",
            "O",
            "/",
            "n",
            "N",
        ):
            self.tree_key(key, count)
        elif key in UP + DOWN:
            self.move(count if key in DOWN else -count)
        elif key in ("<C-e>", "<C-y>"):
            self.scroll(count if key == "<C-e>" else -count)
        elif key in ("<C-d>", "<C-u>", "<C-f>", "<C-b>", "<PageDown>", "<PageUp>"):
            delta = max(1, self.height // 2) if key in ("<C-d>", "<C-u>") else self.height
            self.move(count * (delta if key in ("<C-d>", "<C-f>", "<PageDown>") else -delta))
        elif key == "G" and digits:
            self.goto_line("new", int(digits))
        elif key == "G" and self.visible:
            self.jump(self.path if self.single else self.visible[-1])
            self.index = len(self.rows(self.path)) - 1
            if self.path in self.loading:
                self.restore = ("new", 0, 2**31)
            self.screen_row = self.height - 1
        elif key in ("<Tab>", "<S-Tab>"):
            self.next_file(1 if key == "<Tab>" else -1, True, count)
            self.focus = "diff"
        elif key in ("<Left>", "<Right>", "h"):
            self.left = max(0, self.left + count * (8 if key == "<Right>" else -8))
        elif key == "F":
            self.file_picker()
        elif key == "z":
            self.single = not self.single
            self.message = "Focused file" if self.single else "Continuous diff"
        elif key in ("/", "p", "X"):
            self.prompt = {"/": "/", "p": "Path: ", "X": "Exclude: "}[key]
            self.query = self.filter if key == "p" else self.exclude if key == "X" else ""
        elif key in ("n", "N"):
            self.find("search", 1 if key == "n" else -1, count)
        elif key in ("m", "M"):
            self.find("comment", 1 if key == "m" else -1, count)
        elif key == "t":
            self.style = LAYOUTS[(LAYOUTS.index(self.layout.mode) + 1) % len(LAYOUTS)]
            if self.style == "split" and self.layout.width < 66:
                self.style = "collapsed"
            self.left = 0
        elif key == "T":
            self.style = "auto"
        elif key in ("w", "W", "B", "H", "A", "a"):
            field = {"w": "wrap", "W": "words", "B": "blame", "H": "hide", "A": "annotated", "a": "agents"}[key]
            setattr(self, field, not getattr(self, field))
            self.left = 0
            self.rebuild()
            self.message = f"{field} {'on' if getattr(self, field) else 'off'}"
        elif key in ("{", "}"):
            self.context = max(0, self.context + (1 if key == "}" else -1))
        elif key == "&" and self.path:
            side, line = self.row().address(self.side)
            self.full.symmetric_difference_update([self.path])
            self.expanded[self.path].clear()
            self.relocate(side, line, self.index)
        elif key == " " and self.path:
            self.folded.symmetric_difference_update([self.path])
            self.index = 0
        elif key == "<CR>" and self.selection:
            self.comment("c")
        elif key == "<CR>" and self.path:
            row = self.row()
            if row.kind == "fold":
                self.expanded[self.path].add(row.peer)
            elif row.kind == "context" and row.peer:
                gap = row.peer - 1
                self.expanded[self.path].discard(gap)
                self.index = next(
                    (i for i, item in enumerate(self.rows(self.path)) if item.kind == "fold" and item.peer == gap),
                    self.index,
                )
                self.row()
            elif row.kind == "removed":
                self.style = "unified"
            elif row.kind == "file":
                self.folded.symmetric_difference_update([self.path])
            elif row.note:
                self.note_action(self.selected_note(), "e")
        elif key == "u":
            self.revert_hunk()
        elif key == "U":
            self.undo_revert()
        elif key in ("r", "R"):
            self.mark(key == "R")
        elif key in ("v", "V"):
            side, line = self.row().address(self.side)
            self.selection = (side, line) if line and not self.selection else None
        elif key in ("c", "C", "S"):
            self.comment(key)
        elif key in ("e", "d", "x", "Y", "i"):
            self.note_action(self.selected_note(), key)
        elif (key == "s" and self.selection) or key == "I":
            self.suggest()
        elif key in ("@", "s"):
            self.comments(key == "s")
        elif key == "o":
            self.scopes()
        elif key == "l":
            self.commits()
        elif key == "L":
            self.file_history()
        elif key == "<C-r>":
            self.open(self.comparison.target, kind="refresh")
        elif key == "P":
            self.preview()
        elif key == "y" and self.selection:
            side, first = self.selection
            last = getattr(self.row(), side)
            if not last:
                self.message = "Finish the selection on the same side"
                return
            first, last = sorted((first, last))
            clipboard_text("".join(self.cache[self.path].lines(side)[first - 1 : last]))
            self.selection = None
            self.message = f"Copied {last - first + 1} source lines"
        elif key == "y":
            clipboard_text(self.store.export())
            self.message = "Copied Markdown review"
        self.resize(self.width, self.height)

    def stats(self):
        files = self.eligible
        done = sum(self.store.reviewed(p) for p in files)
        plus, minus = sum(files[p].added for p in self.visible), sum(files[p].removed for p in self.visible)
        visible = f"   {len(self.visible)} visible" if len(self.visible) != len(files) else ""
        return f"{done}/{len(files)} reviewed{visible}   +{plus} −{minus}   {len(self.store.comments)} comments"

    def describe(self, path, row):
        file = self.comparison.files[path]
        item = {"kind": row.kind, "path": display_path(path), "text": row.text, "hunk": row.hunk, "note": row.note}
        mark = self.store.marks.get(path, {})
        if row.kind == "file":
            name = display_path(path)
            if file.source != path:
                name = display_path(file.source) + " → " + name
            count = len(self.by_file.get(path, ()))
            icon = "▸" if path in self.folded else "▾"
            badge = "✓" if self.store.reviewed(path) else file.status
            info = f"  +{file.added} −{file.removed}" if file.added or file.removed else ""
            if file.modes[0] != file.modes[1] and "000000" not in file.modes:
                info += f"  {file.modes[0]} → {file.modes[1]}"
            if count:
                info += f"  ● {count}"
            item["text"] = f"{icon} {badge}  {name}{info}"
        elif row.kind == "hunk":
            if mark.get("done") or row.hunk in mark.get("hunks", []):
                item["text"] += "  ✓"
        elif row.old or row.new:
            loaded = self.cache[path]
            for side in ("old", "new"):
                if self.blame and getattr(row, side) and side not in loaded.blame and (path, side) not in self.blames:
                    oid = self.comparison.base if side == "old" else self.comparison.head
                    name = file.source if side == "old" else path
                    if oid and ":" not in oid:
                        self.blames[path, side] = self.worker.submit(repository.blame, self.root, oid, name)
                cell = loaded.cell(row, side, self.words, self.search if self.highlight else None)
                if cell and self.selection and self.selection[0] == side and path == self.path:
                    start, end = sorted((self.selection[1], getattr(self.row(), side)))
                    cell["selected"] = start <= cell["number"] <= end
                item[side] = cell
        return item

    def viewport(self):
        if not self.path:
            return [], 0
        self.row()
        # Build outwards from the cursor. An unloaded neighbour may expand
        # to many rows, so it must never displace the current file.
        current = self.path, self.index
        previous = []
        before = current
        for _ in range(min(self.height - 1, self.screen_row)):
            before = self.step(*before, -1)
            if before is None:
                break
            previous.append(before)
            if self.rows(before[0])[before[1]].kind == "loading":
                break
        cursor = len(previous)
        positions = list(reversed(previous))
        while current and len(positions) < self.height:
            positions.append(current)
            if self.rows(current[0])[current[1]].kind == "loading":
                break
            current = self.step(*current, 1)
        rows = [self.describe(path, self.rows(path)[index]) for path, index in positions]
        self.screen_row = cursor
        # Pin the header of the first visible file without obscuring the cursor.
        if self.height > 1 and rows[0]["kind"] != "file":
            header = self.describe(positions[0][0], Row("file"))
            header["sticky"] = True
            if cursor == self.height - 1:
                rows[0] = header
            else:
                rows = [header, *rows[: self.height - 1]]
                cursor += 1
        return rows, cursor

    def view(self, height, width):
        panel = self.resize(width, height)
        state = {
            "title": "Review",
            "minimal": self.minimal,
            "focus": self.focus,
            "side": self.side,
            "layout": self.layout.mode,
            "panel": panel,
            "stats": "",
            "path": display_path(self.path),
            "rows": [],
            "cursor_row": 0,
            "labels": [],
            "selected": 0,
            "status": display_path(self.message),
            "prompt": self.prompt + self.query if self.prompt else self.count + self.prefix,
            "left": 0 if self.wrap else self.left,
            "gutter": self.layout.gutter,
            "code_width": self.layout.code_width,
        }
        if self.prompt and self.prompt not in (":", "Find file: "):
            state["prompt"] = ("Regex " if self.regex_mode or self.focus == "tree" else "Literal ") + state["prompt"]
        if self.ready:
            title = self.comparison.target
            if title.startswith("commits "):
                title = f"{len(self.comparison.commits)} selected commits"
            elif self.parents and self.parents[-1][0] == "delta":
                title = f"Since {self.comparison.base[:10]} · {self.parents[-1][1]}"
            state.update(
                title=title,
                base=self.comparison.base,
                head=self.comparison.head,
                stats=self.summary,
                filters=" · ".join(
                    filter(
                        None,
                        [
                            "watch" if self.watch else "",
                            "ignore" if self.ignore and self.ignored else "",
                            "tracked" if not self.untracked and self.comparison.untracked else "",
                            "focus" if self.single else "",
                            self.filter,
                            "−" + self.exclude if self.exclude else "",
                            "unreviewed" if self.hide else "",
                            "annotated" if self.annotated else "",
                            "unresolved" if self.unresolved else "",
                        ],
                    )
                ),
            )
            if panel:
                state["labels"], state["selected"], state["panels"] = sidebar(self, height)
            state["rows"], state["cursor_row"] = self.viewport()
            if self.relative:
                for i, row in enumerate(state["rows"]):
                    if i != state["cursor_row"]:
                        row["relative"] = abs(i - state["cursor_row"])
            if self.highlight and self.matches and self.matches.position and not self.message:
                count = str(len(self.matches.hits)) if self.matches.complete else "…"
                state["status"] = (
                    f"[{self.matches.position}/{count}] /{self.query_text}   n next  N previous  Esc clear"
                )
            if not self.visible and not self.message:
                state["status"] = "No matching files" if self.comparison.files else "No changes between revisions"
        if self.selection and not self.message:
            state["status"] = (
                f"Range from {self.selection[0]} line {self.selection[1]}   c comment   s suggest   Esc cancel"
            )
        if self.request or self.scan:
            state["status"] = "Loading review…" if self.request else "Searching…"
        if self.draft and self.composer:
            state["draft"] = {
                "text": self.composer.document.text,
                "caret": self.composer.cursor,
                "mode": self.composer.mode,
                "prompt": self.composer.prompt + self.composer.prompt_text if self.composer.prompt else "",
                "selection": self.composer._view_selection(0, self.composer.document.line_count),
                "suggestion": "replacement" in self.draft,
                "vim": self.vim,
                "type": self.draft["type"],
                "location": location(self.draft),
            }
        if self.menu:
            menu = self.menu
            items = menu.matches()
            if menu.action == "theme" and items:
                name = items[menu.selected][1]
                try:
                    if not self.theme_preview or self.theme_preview["name"] != name:
                        self.theme_preview = load_theme(name, self.editor.config.theme_directory)
                    state["preview_theme"] = self.theme_preview
                except (ValueError, OSError) as error:
                    state["status"] = str(error)
            if menu.action == "commit":
                items = [(("✓ " if oid in menu.chosen else "  ") + text, oid) for text, oid in items]
            offset = max(0, menu.selected - height + 2)
            state["menu"] = {
                "title": menu.title,
                "query": menu.query,
                "searchable": menu.searchable,
                "labels": [display_path(label) for label, _ in items[offset : offset + height - 1]],
                "selected": menu.selected - offset,
                "action": menu.action,
            }
        return state

    def rpc(self, method, args):
        """Allow tools to inspect or annotate a pinned comparison without driving the UI."""
        if not self.active or not self.ready or self.request:
            raise ValueError("No ready review")
        comparison = self.comparison
        if method == "parabola.review" and not args:
            return {
                "target": comparison.target,
                "base": comparison.base,
                "head": comparison.head,
                "files": [
                    {
                        "path": display_path(path),
                        "source": display_path(file.source),
                        "status": file.status,
                        "reviewed": self.store.reviewed(path),
                    }
                    for path, file in self.eligible.items()
                ],
                "comments": self.store.public_comments(),
            }
        if len(args) != 1 or not isinstance(args[0], dict):
            raise ValueError("Expected a review request")
        request = args[0]
        if (request.get("head"), request.get("base")) != (comparison.head, comparison.base):
            raise ValueError("Review revisions changed")
        side_at_cursor, line_at_cursor = self.row().address(self.side)
        if method == "parabola.review_resolve":
            note = next((n for n in self.store.comments if n["id"] == request.get("id")), None)
            if not note or type(request.get("resolved")) is not bool:
                raise ValueError("Expected a comment ID and resolved flag")
            previous = note["resolved"]
            note["resolved"] = request["resolved"]
        elif method == "parabola.review_comment":
            name, side = request.get("path"), request.get("side", "new")
            start = request.get("start", 0)
            end = request.get("end", start)
            text = request.get("text")
            category = request.get("type", self.store.types[0])
            if (
                not isinstance(name, str)
                or name not in self.eligible
                or side not in ("old", "new")
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start <= end
                or not start
                and end
                or category not in self.store.types
                or not isinstance(text, str)
                or not text.strip()
                or len(text) > 65536
            ):
                raise ValueError("Invalid annotation")
            if end:
                diff = (
                    self.cache[name].diff
                    if name in self.cache
                    else repository.load_diff(self.root, comparison.files[name])
                )
                if end > len(diff.before if side == "old" else diff.after):
                    raise ValueError("Line is outside the selected revision")
            note = self.store.new_note(name, side, start, end, author="Agent")
            note.update(text=text.strip(), type=category)
            self.store.comments.append(note)
        else:
            raise ValueError("Unknown review method")
        selection = self.selection
        self.rebuild()
        self.selection = selection
        self.relocate(side_at_cursor, line_at_cursor, self.index)
        if self.save() is False:
            if method == "parabola.review_resolve":
                note["resolved"] = previous
            else:
                self.store.comments.remove(note)
            self.rebuild()
            raise ValueError(self.message)
        return note["id"]
