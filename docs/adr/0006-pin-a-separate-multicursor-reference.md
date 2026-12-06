# Pin a separate reference for native multicursor

Native multicursor landed after Neovim 0.12.7, so its fixtures target build `v0.13.0-dev-2253+g9ac77ca701` from [commit `9ac77ca701`](https://github.com/neovim/neovim/commit/9ac77ca7017c81c54ef9107e55445da912d210ff). Keep the base and Vimlet fixtures pinned to 0.12.7 so adopting multicursor does not redefine the rest of the editing contract. The recorder rejects mismatched versions; the development build is used only to record or verify multicursor expectations.
