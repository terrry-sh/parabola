"""Record the editing reference or compare it with Vimlet's example trace."""

import argparse
import json
import subprocess
from time import monotonic, sleep

import pynvim
from fixture_data import FIXTURES, SUITES, case_id

VERSION = "NVIM v0.12.7"
MULTICURSOR_VERSION = json.loads((FIXTURES / "neovim-multicursor-pin.json").read_text(encoding="utf-8"))["version"]

SETUP = """
local lines, row, column = ...
vim.o.shadafile = 'NONE'
vim.o.modeline = false
vim.o.whichwrap = 'b,s'
vim.o.clipboard = ''
vim.o.backspace = 'indent,eol,start'
vim.o.startofline = false
vim.bo.autoindent = false
vim.bo.undolevels = -1
vim.api.nvim_buf_set_lines(0, 0, -1, false, lines)
vim.bo.undolevels = 1000
vim.api.nvim_win_set_cursor(0, {row, column})
"""

OBSERVE = """
local lines = vim.api.nvim_buf_get_lines(0, 0, -1, false)
local cursor = vim.api.nvim_win_get_cursor(0)
local offset = cursor[2]
for row = 1, cursor[1] - 1 do offset = offset + #lines[row] + 1 end
local mode = vim.fn.mode(1)
local info = vim.fn.getreginfo('"')
local content = table.concat(info.regcontents or {}, '\\n')
local kind = info.regtype or ''
if kind == 'V' then content = content .. '\\n' end
local result = {text=table.concat(lines, '\\n'), cursor=offset, mode=mode,
                register=content, register_type=kind}
if mode == 'v' or mode == 'V' or mode == string.char(22) then
  local anchor = vim.fn.getpos('v')
  local anchor_offset = anchor[3] - 1
  for row = 1, anchor[2] - 1 do anchor_offset = anchor_offset + #lines[row] + 1 end
  result.anchor = anchor_offset
end
if multicursor then
  local ns = vim.api.nvim_create_namespace('nvim.multicursor')
  local positions = vim.api.nvim_buf_get_extmarks(0, ns, 0, -1, {})
  local extra = {}
  for _, mark in ipairs(positions) do
    local mark_offset = mark[3]
    for row = 1, mark[2] do mark_offset = mark_offset + #lines[row] + 1 end
    table.insert(extra, mark_offset)
  end
  result.extra_cursors = extra
  result.follow = vim.bo.follow
end
return result
"""


def observe(executable, case, *, multicursor=False):
    prefix = case["text"].encode()[:case.get("cursor", 0)]
    row = prefix.count(b"\n") + 1
    column = len(prefix.rsplit(b"\n", 1)[-1])
    argv = [executable, "--headless", "--embed", "-u", "NONE", "--noplugin", "-i", "NONE", "-n"]
    with pynvim.attach("child", argv=argv) as nvim:
        nvim.exec_lua(SETUP, case["text"].split("\n"), row, column)
        # A final mapped key samples state after the queued input without
        # forcing Escape or making the result depend on a fixed delay.
        nvim.exec_lua("""
            local multicursor = ...
            local observe = function()
        """ + OBSERVE + """
            end
            vim.keymap.set({'n', 'i', 'x'}, '<F12>', function()
              vim.g.parabola_observation = observe()
            end)
        """, multicursor)
        keys = nvim.api.replace_termcodes(case["keys"] + "<F12>", True, False, True)
        nvim.api.feedkeys(keys, "t", False)
        deadline = monotonic() + 3
        while (result := nvim.exec_lua("return vim.g.parabola_observation")) is None:
            if monotonic() >= deadline:
                raise RuntimeError(f"Did not observe input for {case['name']}")
            sleep(0.005)
        try:
            nvim.command("qa!")
        except EOFError:
            pass
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nvim", default="nvim")
    parser.add_argument("--nvim-multicursor", help="include the multicursor suite using this pinned development build")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--suite", choices=[*SUITES, "all"], default="all")
    parser.add_argument("--vimlet", help="compare the original base probes with Vimlet's built trace example")
    args = parser.parse_args()
    if args.vimlet and args.suite not in {"base", "all"}:
        parser.error("--vimlet compares the original base probes; use --suite base or all")
    selected = list(SUITES) if args.suite == "all" else [args.suite]
    if args.suite == "all" and not args.nvim_multicursor:
        selected.remove("multicursor")
    executables = {}
    for suite in selected:
        multicursor = suite == "multicursor"
        executable = (args.nvim_multicursor or args.nvim) if multicursor else args.nvim
        expected_version = MULTICURSOR_VERSION if multicursor else VERSION
        executables[suite] = executable, expected_version
        version = subprocess.check_output([executable, "--version"], text=True).splitlines()[0]
        if version != expected_version:
            parser.error(f"{suite}: expected {expected_version}, got {version}")
    probes, probe_results = [], {}
    for suite in selected:
        executable, version = executables[suite]
        input_name, output_name = SUITES[suite]
        cases = json.loads((FIXTURES / input_name).read_text(encoding="utf-8"))
        results = {case_id(case): observe(executable, case, multicursor=suite == "multicursor") for case in cases}
        if len(results) != len(cases):
            raise SystemExit(f"{input_name} contains duplicate case IDs")
        output = FIXTURES / output_name
        if args.write:
            output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            expected = json.loads(output.read_text(encoding="utf-8"))
            if results != expected:
                differences = sorted(key for key in results.keys() | expected.keys()
                                     if results.get(key) != expected.get(key))
                raise SystemExit(f"{suite} observations differ: {', '.join(differences)}")
        verb = "Recorded" if args.write else "Verified"
        print(f"{verb} {len(results)} {suite} observations against {version}")
        if suite == "base" and args.vimlet:
            probes = [case for case in cases if case.get("source") == "vimlet" or case.get("probe")]
            probe_results = results
    if args.vimlet:
        inputs = "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in probes)
        trace = subprocess.run([args.vimlet], input=inputs, capture_output=True, text=True, check=True)
        failures = 0
        for case, line in zip(probes, trace.stdout.splitlines(), strict=True):
            actual = json.loads(line)
            expected = probe_results[case_id(case)]
            difference = {key: (value, actual.get(key)) for key, value in expected.items() if actual.get(key) != value}
            if difference:
                failures += 1
                print(f"Vimlet differs on {case['name']}: {difference}")
        print(f"Vimlet matched {len(probes) - failures}/{len(probes)} cases")
        return bool(failures)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
