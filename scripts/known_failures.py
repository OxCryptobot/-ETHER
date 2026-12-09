#!/usr/bin/env python3
"""Batch 19: honest tracking of the known full-suite failures (tests/known_failures.txt).

The known failures are NOT skipped or quarantined from the suite: on the host they are the failing tests the goal
scanner turns into goals (the self-improvement work queue). This script only tells a batch run which failures are
new (a regression the batch must fix), which are known, and which known ones now pass (remove them from the list).

usage: python -m pytest -q -rf ... > out.txt; python scripts/known_failures.py out.txt [--update]
Reads "FAILED <nodeid>" lines (pytest -rf) or a junit xml. Exit 1 when there is a new failure.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KNOWN = ROOT / "tests" / "known_failures.txt"


def load_known(path: Path = KNOWN) -> set:
    if not path.is_file():
        return set()
    return {ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")}


def failures_from(path: Path) -> set:
    text = path.read_text(encoding="utf-8", errors="replace")
    if text.lstrip().startswith("<"):
        out = set()
        for case in ET.fromstring(text).iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                f = (case.get("file") or case.get("classname", "").replace(".", "/") + ".py")
                out.add(f + "::" + case.get("name", ""))
        return out
    return {m.group(1) for m in re.finditer(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", text, re.M)}


def compare(failed: set, known: set) -> dict:
    return {"failed": len(failed), "known": len(known), "new": sorted(failed - known),
            "fixed": sorted(known - failed), "still_known": len(failed & known)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("--update", action="store_true", help="drop fixed entries from tests/known_failures.txt")
    a = ap.parse_args(argv)
    known = load_known()
    res = compare(failures_from(Path(a.report)), known)
    if a.update and res["fixed"]:
        keep = sorted(known - set(res["fixed"]))
        head = "# known full-suite failures (tracked, never skipped); scripts/known_failures.py\n"
        KNOWN.write_text(head + "\n".join(keep) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=1))
    return 1 if res["new"] else 0


if __name__ == "__main__":
    sys.exit(main())
