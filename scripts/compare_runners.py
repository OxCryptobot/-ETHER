#!/usr/bin/env python3
"""Side-by-side log skeleton for ETHER vs external tools (manual fill for others)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.dotenv import load_dotenv
from core.pipeline import Pipeline

load_dotenv(ROOT / ".env")

HOLDOUT = ROOT / "memory" / "quizzes" / "holdout_v1.json"


def main() -> int:
    import argparse
    import json
    from pathlib import Path
    import sys
    from datetime import datetime, timezone
    import time

    ROOT = Path(__file__).resolve().parents[1]
    HOLDOUT = ROOT / "memory" / "quizzes" / "holdout_v1.json"

    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=5)
    args = ap.parse_args()

    if not HOLDOUT.exists():
        # Day-3 dataset policy: memory/quizzes/ is untracked; degrade, don't crash.
        print(
            f"missing {HOLDOUT} — untracked eval data (Day-3); restore a "
            "local copy (see scripts/expand_holdout.py)",
            file=sys.stderr,
        )
        return 2

    try:
        holdout_data = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"Failed to parse {HOLDOUT}: {e}", file=sys.stderr)
        return 1

    tasks = holdout_data.get("tasks") or []
    if not isinstance(tasks, list):
        print("Invalid 'tasks' field in holdout data", file=sys.stderr)
        return 1

    tasks = tasks[: args.limit]
    pipe = Pipeline()
    rows = []
    t0 = time.perf_counter()

    for t in tasks:
        if not isinstance(t, dict):
            print(f"Skipping non-dictionary task entry", file=sys.stderr)
            continue

        tid = t.get("id")
        if not isinstance(tid, str):
            print(f"Task missing or invalid id: {t}", file=sys.stderr)
            continue

        print(f"ETHER {tid}...", flush=True)
        st = time.perf_counter()
        try:
            r = pipe.run(t["objective"])
        except Exception as e:
            print(f"Error running task {tid}: {e}", file=sys.stderr)
            rows.append({"id": tid, "ETHER": "fail", "ETHER_ms": 0.0, "ETHER_conf": None})
            continue

        ms = (time.perf_counter() - st) * 1000
        ok = r.status == "complete" and r.sandbox and r.sandbox.exit_code == 0
        rows.append(
            {
                "id": tid,
                "ETHER": "pass" if ok else "fail",
                "ETHER_ms": round(ms, 1),
                "ETHER_conf": r.confidence,
                "Aider": "",  # fill manually
                "Continue": "",
                "Cursor": "",
                "notes": "",
            }
        )
        print(f"  {'PASS' if ok else 'FAIL'} {ms:.0f}ms", flush=True)

    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    out_dir = ROOT / "memory" / "bench"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"compare_{day}.md"
    lines = [
        f"# Side-by-side compare {day}",
        "",
        "Protocol: METHODOLOGY.md — ETHER column auto; other tools filled by human.",
        "",
        "| Task | ETHER | ms | conf | Aider | Continue | Cursor | notes |",]


if __name__ == "__main__":
    raise SystemExit(main())
