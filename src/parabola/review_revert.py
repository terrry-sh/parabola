"""Checked, reversible changes to the local side of a review."""

import os
from dataclasses import dataclass, replace
from stat import S_IMODE, S_ISREG

from .changes import git, read_worktree
from .document import Document, disk_state
from .review_git import current, run


def find_buffer(editor, path):
    return next((b for b in editor._buffers.values() if b.path_key == path), None)


def checkout(root):
    result = git(root, "rev-parse", "--verify", "--quiet", "HEAD")
    return current(root), result.stdout.decode().strip()


@dataclass(frozen=True)
class HunkEdit:
    path: str
    branch: str
    tip: str
    target: str
    destination: str
    before: str | None
    after: str | None
    mode: str
    permissions: int = 0o644
    index_entry: bytes | None = None

    @classmethod
    def plan(cls, editor, comparison, file, diff, number):
        root = editor.git.root
        branch, tip = checkout(root)
        if comparison.local:
            if (branch, tip) != (comparison.branch, comparison.tip):
                raise ValueError("Checkout changed. Refresh the review first.")
            target = comparison.target
        else:
            if tip != comparison.head:
                raise ValueError("Read-only snapshot. Check out the reviewed tip to revert a hunk.")
            # Keep reviewing the branch with the local correction included.
            target = comparison.target.split("...")[0] + " --working" if "..." in comparison.target else "working"
        staged = target == "staged"
        path = root / file.path
        buffer = find_buffer(editor, path)
        dirty = buffer is not None and buffer.document.dirty
        destination = "index" if staged else "buffer" if dirty else "working file"
        mode = file.modes[0] if file.status == "D" else file.modes[1]
        if not mode.startswith("100") or file.binary or diff.note:
            raise ValueError("Only regular text hunks can be reverted")
        before = None if file.status == "D" else "".join(diff.after)
        after = diff.reverted(number, preserve_eol=not staged)
        if file.status == "A" and destination != "buffer":
            after = None
        permissions = int(mode[-3:], 8)
        if destination == "working file" and before is not None:
            permissions = S_IMODE(path.lstat().st_mode) & 0o777
        entry = None
        if target == "unstaged":
            entry = b""
            if file.modes[0] != "000000":
                entry = f"{file.modes[0]} {file.blobs[0]} 0\t".encode() + os.fsencode(file.path) + b"\0"
        edit = cls(file.path, branch, tip, target, destination, before, after, mode, permissions, entry)
        edit.check(editor)
        return edit

    @property
    def action(self):
        if self.destination == "index":
            return "Unstage hunk"
        if self.after is None:
            return "Delete added file"
        if self.before is None:
            return "Restore deleted file"
        return "Revert hunk in " + self.destination

    def check(self, editor):
        root = editor.git.root
        path = root / self.path
        if checkout(root) != (self.branch, self.tip):
            raise ValueError("Checkout changed. Refresh the review first.")
        # Use a literal path and compare stage 0, including the mode. Never
        # replace unmerged entries or stage the contents of the working file.
        entries = run(root, "--literal-pathspecs", "ls-files", "--stage", "-z", "--", self.path)
        if entries and (entries.count(b"\0") != 1 or not entries.partition(b"\t")[0].endswith(b" 0")):
            raise ValueError("Path has conflicts or is no longer a file")
        if self.index_entry is not None and self.index_entry != entries:
            raise ValueError("Index changed. Refresh the review first.")
        if self.destination == "index":
            expected = b""
            if self.before is not None:
                oid = run(root, "hash-object", "--stdin", input=self.before.encode()).strip()
                expected = self.mode.encode() + b" " + oid + b" 0\t" + os.fsencode(self.path) + b"\0"
            if entries != expected:
                raise ValueError("Index changed. Refresh the review first.")
            return
        if not path.is_relative_to(root) or path.resolve() != path or ".git" in path.relative_to(root).parts:
            raise ValueError("Unsafe working path")
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        if info and not S_ISREG(info.st_mode):
            raise ValueError("Working path is no longer a regular file")
        buffer = find_buffer(editor, path)
        if buffer:
            doc = buffer.document
            if doc.encoding != "utf-8" or doc.pending or doc.text + doc.final_ending != (self.before or ""):
                raise ValueError("Buffer differs from the review. Refresh first.")
            doc.check_disk(path)
            if doc.dirty != (self.destination == "buffer"):
                raise ValueError("Buffer state changed. Refresh the review first.")
        if self.destination == "buffer":
            if not buffer:
                raise ValueError("Reviewed buffer is no longer open")
            return
        version = disk_state(path)
        content = read_worktree(path)
        if (
            content.note
            or content.text != self.before
            or (info and S_IMODE(info.st_mode) & 0o777 != self.permissions)
        ):
            raise ValueError("Working file changed. Refresh the review first.")
        return version

    def apply(self, editor):
        root = editor.git.root
        path = root / self.path
        version = self.check(editor)
        if self.destination == "index":
            if self.after is None:
                # Use the repository's object ID width, including on unborn branches.
                oid = run(root, "hash-object", "--stdin", input=b"").strip()
                entry = b"0 " + b"0" * len(oid)
            else:
                oid = run(root, "hash-object", "-w", "--stdin", input=self.after.encode()).strip()
                entry = self.mode.encode() + b" " + oid
            run(root, "update-index", "-z", "--index-info", input=entry + b"\t" + os.fsencode(self.path) + b"\0")
        else:
            buffer = find_buffer(editor, path)
            if self.destination == "working file":
                # Reuse the editor's atomic, version-checked write without
                # formatting or adding a newline to the reviewed bytes.
                doc = Document(path=path)
                doc.disk_version = version
                if self.after is None:
                    doc.check_disk(path)
                    path.unlink()
                    doc.disk_version = None
                else:
                    if self.before is None:
                        path.parent.mkdir(parents=True, exist_ok=True)
                    doc.save(text=self.after, insert_final_newline=False)
                    if self.before is None:
                        path.chmod(self.permissions)
                        doc.disk_version = disk_state(path)
                if buffer:
                    buffer.document.disk_version = doc.disk_version
                    buffer.external_notice = ""
            if buffer:
                editor._apply_buffer_text(
                    buffer, self.after or "", saved=self.destination == "working file", include_ending=True
                )
        editor.git.refresh()
        return replace(self, before=self.after, after=self.before)
