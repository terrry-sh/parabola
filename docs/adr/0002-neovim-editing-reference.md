# Pin Neovim as the editing reference

[Neovim v0.13.0](https://github.com/neovim/neovim/releases/tag/v0.13.0) defines observable behavior for Parabola's supported modal editing commands, including native multicursor. All three suites share the [release pin](../../tests/fixtures/neovim-pin.json). Language-independent JSON fixtures let us compare Parabola against the same expectations; the development runner records or verifies those expectations from headless Neovim over stdio. Parabola has no runtime dependency on Neovim.
