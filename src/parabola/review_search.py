"""Search the rendered diff, loading files through the normal bounded review cache."""

from bisect import bisect_left, bisect_right
from time import monotonic

from .changes import line_text


class Matches:
    def __init__(self, review):
        self.paths = [review.path] if review.single else review.visible
        self.pattern = review.search
        self.layout = review.layout
        self.pending = 0
        self.hits = []
        self.position = 0

    @property
    def complete(self):
        return self.pending == len(self.paths)

    def index(self, review):
        deadline = monotonic() + 0.015
        while not self.complete:
            path = self.paths[self.pending]
            rows = review.rows(path)
            if rows[-1].kind == "loading":
                # Prefetch neighbours without queuing the entire repository.
                for following in self.paths[self.pending + 1 : self.pending + 4]:
                    review.rows(following)
                return
            for index, row in enumerate(rows):
                if row.offsets != (0, 0):
                    continue
                if row.old or row.new:
                    for side in ("new", "old"):
                        line = getattr(row, side)
                        if not line:
                            continue
                        text = line_text(review.cache[path].lines(side)[line - 1])
                        if self.pattern.search(text, timeout=0.015):
                            self.hits.append((self.pending, index, side))
                        if row.kind == "context":
                            break
                else:
                    text = review.describe(path, row)["text"]
                    if self.pattern.search(text, timeout=0.015):
                        self.hits.append((self.pending, index, "new"))
            self.pending += 1
            if monotonic() >= deadline:
                return

    def navigate(self, review, direction, count):
        if not self.hits:
            if self.complete:
                review.message = "No match in visible diff"
            return self.complete
        cursor = self.paths.index(review.path), review.index, review.side
        if direction > 0:
            i = bisect_right(self.hits, cursor) + count - 1
        else:
            i = bisect_left(self.hits, cursor) - count
        # Land on the first known result without waiting for every file.
        # Wrapping and backward jumps need the remaining results first.
        if not self.complete and (cursor[0] >= self.pending or not 0 <= i < len(self.hits)):
            return False
        i %= len(self.hits)
        self.position = i + 1
        file_index, row, side = self.hits[i]
        path = self.paths[file_index]
        review.jump(path, row)
        review.side = side
        if path not in review.cache and path not in review.folded:
            review.restore = side, 0, row
        review.screen_row = min(3, review.height // 3)
        return True
