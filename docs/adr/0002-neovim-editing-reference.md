# Pin Neovim as the editing reference

Neovim 0.12.7 defines observable behavior for Parabola's base modal editing commands. Language-independent JSON fixtures let us compare a candidate engine or Parabola against the same expectations; the development runner can record those expectations from headless Neovim over stdio. Parabola has no runtime dependency on Neovim, and [multicursor uses its own reference build](0006-pin-a-separate-multicursor-reference.md).
