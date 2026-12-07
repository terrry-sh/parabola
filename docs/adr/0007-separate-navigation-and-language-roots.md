# Separate navigation and language roots

A directory launch fixes the navigation root explicitly; a file launch uses the nearest Git root or the file's parent. Discovery uses Python and Git ignore rules so a normal install can navigate without shell tools. Python tooling can use a nearer `pyproject.toml`, and each language server is shared by the buffers in its workspace so hidden, unsaved documents remain visible to it.
