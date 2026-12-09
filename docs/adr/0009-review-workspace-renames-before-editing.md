# Review workspace renames before editing buffers

Parabola previews language-server rename edits and validates every target before applying them as one undoable transaction per affected buffer, including buffers opened for the rename. The normal save and conflict rules govern writing those buffers to disk, so a rename remains reviewable and reversible before any file is written.
