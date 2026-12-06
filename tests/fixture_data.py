"""Paths and identifiers shared by the fixture runner and recorder."""

from pathlib import Path

FIXTURES = Path(__file__).with_name("fixtures")
SUITES = {
    "base": ("cases.json", "neovim-0.12.7.json"),
    "vimlet": ("vimlet-0.2.1.json", "neovim-0.12.7-vimlet.json"),
    "multicursor": ("multicursor.json", "neovim-9ac77ca701-multicursor.json"),
}


def case_id(case):
    if "upstream_case" in case:
        return f"vimlet-0.2.1:{case['upstream_case']:03d}"
    return case["name"]
