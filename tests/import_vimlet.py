"""Extract reviewed cases from Vimlet 0.2.1's MIT-licensed JSON corpus."""

import argparse
import hashlib
import json
from pathlib import Path

from fixture_data import FIXTURES, SUITES

SOURCE_SHA256 = "8d8580aa585c17b59042c5a2614c7a32f17f4cdcebc07362c4972c96fa5a2efa"

# One-based indices in Vimlet's published file. These exercise supported
# commands, excluding scenarios already covered by the base suite.
SELECTION = (
    "2-5,8-9,11,13-14,16-17,20-26,30,32-34,38-50,52-54,56,58,62-70,74-84,87-88,105-110,112,"
    "116-121,123-128,132-133,137-145,149,160-163,165-171,173,176-180,185-186,190,"
    "192-195,197-202,204-210,212-213,218,221-227,230-231,236-238,240,242-257,259-260,263-266,"
    "271-280,282-288,291-293,296-393"
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path, help="Vimlet v0.2.1 tests/conformance.json")
    args = parser.parse_args()
    data = args.corpus.read_bytes()
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA256:
        parser.error("the input does not match Vimlet v0.2.1's published corpus")
    upstream = json.loads(data)
    cases = []
    for selection in SELECTION.split(","):
        first, _, last = selection.partition("-")
        for index in range(int(first), int(last or first) + 1):
            case = upstream[index - 1]
            cases.append({
                "upstream_case": index,
                "name": case.get("name", case["keys"]),
                "text": case["text"],
                "cursor": case.get("cursor", 0),
                "keys": case["keys"],
            })
    output = FIXTURES / SUITES["vimlet"][0]
    rows = ",\n".join(f"  {json.dumps(case, ensure_ascii=False)}" for case in cases)
    output.write_text(f"[\n{rows}\n]\n", encoding="utf-8")
    print(f"Imported {len(cases)} of {len(upstream)} upstream cases into {output.name}")


if __name__ == "__main__":
    main()
