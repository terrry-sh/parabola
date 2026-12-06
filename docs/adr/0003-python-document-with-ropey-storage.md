# Own documents in Python and wrap Ropey

Python owns the session, document, edit transactions, and undo policy; a small Parabola-owned PyO3 extension exposes Ropey as text storage. Follow Helix's conventions for character offsets, selections, and line endings so the document model stays independent of modal command semantics. Move document operations behind the same Python-facing API if the Rust/Python boundary makes them awkward or slow.
