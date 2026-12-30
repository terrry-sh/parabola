"""Git comparisons backed by commits or frozen local content."""

import hashlib
import os
import subprocess
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from stat import S_ISREG

from .changes import (
    NON_REGULAR,
    Content,
    Diff,
    Status,
    display_path,
    git,
    read_blob,
    read_worktree,
    snapshot,
)

GIT_ERRORS = (OSError, ValueError, subprocess.SubprocessError)


def run(root, *args, **kwargs):
    result = git(root, *args, **kwargs)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or f"Git {args[0]} failed")
    return result.stdout


def resolve(root, ref):
    if not ref or ref.startswith("-") or any(c.isspace() for c in ref):
        raise ValueError("Expected a branch, tag or commit")
    return run(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def current(root):
    result = git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    return result.stdout.decode(errors="replace").strip() or resolve(root, "HEAD")


def branches(root):
    head = current(root)
    default = git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    names = run(
        root, "for-each-ref", "--format=%(refname:short)%09%(symref)", "refs/heads", "refs/remotes", "refs/tags"
    ).decode(errors="replace")
    names = [line[:-1] for line in names.splitlines() if line.endswith("\t")]
    bases = [default.stdout.decode(errors="replace").strip(), "main", "master", *names]
    return list(dict.fromkeys([head, *names])), list(dict.fromkeys(b for b in bases if b in names))


@dataclass(frozen=True)
class File:
    path: str
    source: str
    status: str
    modes: tuple[str, str]
    blobs: tuple[str, str]
    added: int
    removed: int
    binary: bool
    frozen: Content | None = None
    generated_override: bool | None = None

    @property
    def identity(self):
        return [self.source, *self.modes, *self.blobs]

    @property
    def generated(self):
        if self.generated_override is not None:
            return self.generated_override
        return self.path.endswith(
            (
                ".lock",
                "-lock.json",
                ".min.js",
                ".min.css",
                ".generated.go",
                ".generated.ts",
                ".pb.go",
                "pnpm-lock.yaml",
                ".gen.ts",
            )
        )


@dataclass
class Comparison:
    target: str
    base: str
    head: str
    files: dict[str, File]
    commits: list[tuple[str, str]]
    start: str
    branch: str = ""
    tip: str = ""
    unstaged: dict[str, Status] = field(default_factory=dict)
    untracked: set[str] = field(default_factory=set)

    @property
    def local(self):
        return bool(self.branch)

    @property
    def pinned(self):
        return self.target.startswith(("commit ", "commits ")) or self.target == f"{self.base}..{self.head}"

    @property
    def storage_key(self):
        return self.target + ("@" + self.branch if self.local else "")


def tips(root, target):
    op = "..." if "..." in target else ".."
    left, right = target.split(op, 1)
    return resolve(root, left), resolve(root, right)


def file_list(data):
    # --raw and --numstat describe the same files in order. A rename has
    # two NUL-delimited names and an empty numstat path before the pair.
    records = iter(data.split(b"\0"))
    entries = []
    record = next(records)
    while record.startswith(b":"):
        old, new, left, right, status = record[1:].decode().split()
        source = os.fsdecode(next(records))
        path = os.fsdecode(next(records)) if status[0] in "RC" else source
        entries.append((path, source, status[0], (old, new), (left, right)))
        record = next(records)
    files = {}
    for entry in entries:
        added, removed, name = record.split(b"\t", 2)
        if not name:
            next(records)
            name = next(records)
        if os.fsdecode(name) != entry[0]:
            raise ValueError("Inconsistent Git diff statistics")
        binary = added == b"-"
        files[entry[0]] = File(*entry, 0 if binary else int(added), 0 if binary else int(removed), binary)
        record = next(records)
    return dict(sorted(files.items(), key=lambda pair: pair[0].split("/")))


def history(root, revision, path=None):
    args = ["--follow", revision, "--", path] if path else [revision, "--"]
    data = run(
        root,
        "--literal-pathspecs",
        "log",
        "--topo-order",
        "--no-color",
        "--no-show-signature",
        "--format=%H%x09%s",
        *args,
    )
    return [
        (oid, title)
        for line in data.decode(errors="replace").split("\n")
        if line
        for oid, _, title in [line.partition("\t")]
    ]


OPTIONS = (
    "--raw",
    "--numstat",
    "-z",
    "--no-abbrev",
    "--no-ext-diff",
    "--no-textconv",
    "--ignore-submodules=none",
    "--no-color",
    "-M",
)


def path_list(names):
    return b"".join(os.fsencode(name) + b"\0" for name in names)


def generated_attributes(root, files, *source, environment=None):
    """Read attributes from the tree being reviewed, including explicit opt-outs."""
    if not files:
        return files
    result = git(
        root,
        "check-attr",
        *source,
        "--stdin",
        "-z",
        "linguist-generated",
        input=path_list(files),
        environment=environment,
    )
    if result.returncode:
        # Older Git versions cannot query attributes in an arbitrary tree.
        return files
    fields = iter(result.stdout.split(b"\0"))
    for path, _, value in zip(fields, fields, fields):
        if value in (b"set", b"true", b"unset", b"false"):
            name = os.fsdecode(path)
            files[name] = replace(files[name], generated_override=value in (b"set", b"true"))
    return files


def branch_pair(root, target):
    op = "..." if "..." in target or ".." not in target else ".."
    left, _, right = target.partition(op)
    if not right or "HEAD" in (left, right):
        branch = current(root)
        right = branch if right in ("", "HEAD") else right
        left = branch if left == "HEAD" else left
    return left, op, right


def compare(root, target, buffers=None):
    if target in ("staged", "unstaged", "working") or target.endswith(" --working"):
        return local_comparison(root, target, buffers or {})
    if target.startswith("commits "):
        return combine(root, target.split()[1:])
    if target.startswith("commit "):
        head = resolve(root, target[7:])
        parents = run(root, "rev-list", "--parents", "-1", head).decode().split()
        base = parents[1] if len(parents) > 1 else ""
        start = base
        target = "commit " + head
        commits = [(head, run(root, "show", "-s", "--format=%s", head).decode(errors="replace").strip())]
    else:
        left, op, right = branch_pair(root, target)
        start, head = resolve(root, left), resolve(root, right)
        target = left + op + right
        if op == "...":
            ancestor = git(root, "merge-base", start, head)
            if ancestor.returncode:
                raise ValueError("No common ancestor. Use base..feature to compare tips.")
            base = ancestor.stdout.decode().strip()
        else:
            base = start
        commits = history(root, start + ".." + head)
    if base:
        data = run(root, "diff", *OPTIONS, base, head, "--")
    else:
        data = run(root, "diff-tree", "--root", "-r", "--no-commit-id", *OPTIONS, head, "--")
    files = generated_attributes(root, file_list(data), "--source=" + head)
    return Comparison(target, base, head, files, commits, start)


def load_diff(root, file):
    contents = []
    try:
        for i, (mode, oid) in enumerate(zip(file.modes, file.blobs)):
            if i == 1 and file.frozen is not None:
                contents.append(file.frozen)
            elif mode == "000000":
                contents.append(Content())
            elif not mode.startswith("100"):
                return Diff([], [], False, NON_REGULAR)
            elif file.binary:
                return Diff([], [], False, "Binary file")
            else:
                content = read_blob(root, oid)
                if content.text is None and not content.note:
                    raise ValueError(f"Git object unavailable: {oid}")
                contents.append(content)
        diff = Diff.compare(*contents)
        if not diff.note and not diff.hunks():
            diff.note = "Renamed without text changes" if file.status == "R" else "File mode changed"
        return diff
    except GIT_ERRORS as error:
        return Diff([], [], False, str(error))


def blame(root, revision, path):
    result = run(root, "--literal-pathspecs", "blame", "--line-porcelain", revision, "--", path)
    return [line[7:].decode(errors="replace") for line in result.split(b"\n") if line.startswith(b"author ")]


def state_directory(root):
    directory = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return directory / "parabola" / "reviews" / hashlib.sha256(os.fsencode(root)).hexdigest()


def local_comparison(root, target, buffers):
    staged = target == "staged"
    state = snapshot(root, set() if staged else set(buffers))
    if any(item.conflict for item in state.files.values()):
        raise ValueError("Resolve unmerged paths before reviewing local changes")
    branch = current(root)
    tip = state.head
    # Git recognizes the empty tree even in an unborn repository.
    base = tip or run(root, "hash-object", "-t", "tree", "--stdin", input=b"").decode().strip()
    commits = []
    if target.endswith(" --working"):
        ref = target.removesuffix(" --working").strip()
        if not tip:
            raise ValueError("Branch review requires a commit")
        start = resolve(root, ref)
        base = run(root, "merge-base", start, tip).decode().strip()
        commits = history(root, start + ".." + tip)
    if staged:
        files = file_list(run(root, "diff", *OPTIONS, "--cached", base, "--"))
    elif target == "unstaged":
        # Compare with the real index without writing a tree into the repository.
        entries = run(root, "ls-files", "--stage", "-z")
        base = "index:" + hashlib.sha256(entries).hexdigest()
        files = working_files(root, state, None, buffers)
    else:
        files = working_files(root, state, base, buffers)
    digest = hashlib.sha256()
    for file in files.values():
        digest.update(os.fsencode(file.path) + b"\0" + file.blobs[1].encode() + file.modes[1].encode())
    head = ("index:" if staged else "working:") + digest.hexdigest()
    generated_attributes(root, files, *(["--cached"] if staged else []))
    unstaged = (
        {}
        if staged
        else {
            path: status
            for path, status in state.files.items()
            if path in files and (status.worktree != "." or status.untracked)
        }
    )
    untracked = {p for p, status in unstaged.items() if status.untracked}
    untracked.update(
        p
        for p in buffers
        if p in files and files[p].status == "A" and p not in state.files and not (root / p).exists()
    )
    return Comparison(target, base, head, files, commits, base, branch, tip, unstaged, untracked)


def working_files(root, state, base, buffers):
    # Read only changed paths. Freeze the results before presenting the review so
    # an edit between visiting two files cannot silently move a comment.
    revisions = [base] if base is not None else []
    files = file_list(run(root, "diff", *OPTIONS, *revisions, "--"))
    paths = set(files) | {p for p, status in state.files.items() if status.untracked}
    paths.update(set(buffers) & (state.files.keys() | state.allowed))
    for name in sorted(paths):
        path = root / name
        file = files.get(name)
        if not file:
            untracked = name in state.files and state.files[name].untracked
            mode, oid = "000000", ""
            if not (untracked and base in (None, state.head)):
                # Dirty buffers can differ even when Git reports no disk edit.
                if base is None:
                    old = run(root, "--literal-pathspecs", "ls-files", "--stage", "-z", "--", name)
                    if old:
                        mode, oid, _ = old.partition(b"\t")[0].decode().split()
                else:
                    old = run(root, "--literal-pathspecs", "ls-tree", "-z", base, "--", name)
                    if old:
                        mode, _, oid = old.partition(b"\t")[0].decode().split()
            file = File(name, name, "M" if oid else "A", (mode, "100644"), (oid, ""), 0, 0, False)
        try:
            stat = path.lstat()
        except FileNotFoundError:
            stat = None
        if path.parent.resolve() != path.parent or stat and not S_ISREG(stat.st_mode):
            after = Content(note=NON_REGULAR)
        elif name in buffers:
            after = Content.from_bytes(buffers[name].encode())
        else:
            after = read_worktree(path)
        if after.text is None and not after.note:
            if file.modes[0] == "000000":
                files.pop(name, None)
            else:
                files[name] = replace(file, status="D", modes=(file.modes[0], "000000"), blobs=(file.blobs[0], ""))
            continue
        mode = "100755" if stat and stat.st_mode & 0o111 else "100644"
        signature = after.text
        if signature is None:
            signature = buffers.get(name, f"{after.note} {stat.st_size} {stat.st_mtime_ns}" if stat else after.note)
        fingerprint = hashlib.sha256(signature.encode()).hexdigest()
        status = "R" if file.source != name else "A" if file.modes[0] == "000000" else "M"
        # An untracked addition and the same file after staging share a base.
        before = "" if status == "A" else file.blobs[0]
        file = replace(file, status=status, modes=(file.modes[0], mode), blobs=(before, fingerprint), frozen=after)
        if name in buffers or status == "A" or (name in state.files and state.files[name].untracked):
            diff = load_diff(root, file)
            if status == "M" and file.modes[0] == mode and diff.before == diff.after and not after.note:
                files.pop(name, None)
                continue
            file = replace(
                file,
                added=sum(d - c for tag, a, b, c, d in diff.ops if tag != "equal"),
                removed=sum(b - a for tag, a, b, c, d in diff.ops if tag != "equal"),
            )
        files[name] = file
    return dict(sorted(files.items(), key=lambda item: item[0].split("/")))


def combine(root, revisions):
    """Replay exactly the chosen first-parent patches, oldest first, in a private index."""
    if not revisions:
        raise ValueError("Select one or more commits")
    commits = [resolve(root, ref) for ref in revisions]
    if len(commits) == 1:
        return compare(root, "commit " + commits[0])
    parent = run(root, "rev-list", "--parents", "-1", commits[0]).decode().split()
    base = (
        parent[1]
        if len(parent) > 1
        else run(root, "hash-object", "-t", "tree", "--stdin", input=b"").decode().strip()
    )
    objects = run(root, "rev-parse", "--path-format=absolute", "--git-path", "objects").rstrip(b"\n")
    with tempfile.TemporaryDirectory(prefix="parabola-commits-") as tmp:
        directory = Path(tmp) / "objects"
        directory.mkdir()
        env = {
            "GIT_INDEX_FILE": str(Path(tmp) / "index"),
            "GIT_OBJECT_DIRECTORY": str(directory),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.fsdecode(objects),
        }
        run(root, "read-tree", base, environment=env)
        for oid in commits:
            patch = run(
                root,
                "diff-tree",
                "--root",
                "--diff-merges=first-parent",
                "-p",
                "-r",
                "--no-commit-id",
                "--binary",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--no-renames",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                oid,
                "--",
            )
            if patch:
                try:
                    run(root, "apply", "--cached", "--whitespace=nowarn", "-", input=patch, environment=env)
                except ValueError as error:
                    raise ValueError(f"Cannot combine {oid[:10]}. Include its dependencies. {error}") from error
        files = file_list(run(root, "diff", *OPTIONS, "--cached", base, "--", environment=env))
        for path, file in files.items():
            if file.modes[1].startswith("100"):
                files[path] = replace(file, frozen=read_blob(root, file.blobs[1], environment=env))
        generated_attributes(root, files, "--cached", environment=env)
        head = "selection:" + run(root, "write-tree", environment=env).decode().strip()
    subjects = run(root, "log", "--no-show-signature", "--no-walk=unsorted", "--format=%H%x09%s", *commits, "--")
    entries = [tuple(s.split("\t", 1)) for s in subjects.decode(errors="replace").split("\n") if s]
    return Comparison("commits " + " ".join(commits), base, head, files, entries[::-1], base)


def stage_reviewed(root, comparison, names):
    """Validate the full selection before one literal-path Git index update."""
    state = snapshot(root, set())
    if not names or state.head != comparison.tip or current(root) != comparison.branch:
        raise ValueError("Checkout changed. Refresh the review before staging.")
    for name in names:
        file = comparison.files[name]
        path = root / name
        if name not in comparison.unstaged or state.files.get(name) != comparison.unstaged[name]:
            raise ValueError(f"Index changed for {display_path(name)}. Refresh before staging.")
        if path.resolve() != path:
            raise ValueError(f"Cannot stage a symlink from Review: {display_path(name)}")
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        if file.status == "D":
            matches = info is None
        else:
            matches = (
                info
                and S_ISREG(info.st_mode)
                and file.frozen
                and not file.frozen.note
                and file.frozen == read_worktree(path)
                and bool(info.st_mode & 0o111) == (file.modes[1] == "100755")
            )
        if not matches:
            raise ValueError(f"Missing, changed or non-text file: {display_path(name)}. Nothing staged.")
    run(root, "--literal-pathspecs", "add", "--pathspec-from-file=-", "--pathspec-file-nul", input=path_list(names))
