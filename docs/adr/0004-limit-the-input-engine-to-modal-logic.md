# Keep the input engine focused on modal logic

The input engine interprets keys and may keep the modal state needed to do so; the host supplies text or editor services as needed and owns file operations, document mutations, and undo history. For the MVP, use a small Python interpreter: the supported command slice fits there without a cross-language adapter for Vimlet's host operations and document-version acknowledgments. The [Vimlet comparison](../implementation-plan.md#1-prove-the-editing-core) and editing fixtures remain available if the supported command set grows.
