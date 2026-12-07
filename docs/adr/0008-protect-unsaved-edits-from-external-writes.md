# Protect unsaved edits from external writes

Reload clean buffers after external edits and start a fresh undo history, but preserve the displayed text when the file disappears. Ordinary writes refuse to overwrite a disk version the editor has not loaded; `:e!` and `:w!` let the user choose which version to keep.
