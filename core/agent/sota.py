"""One loop. The model writes. The tests keep. No stub is injected."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

STATE = "artifacts/sota.json"


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def load(root: Path) -> Dict[str, Any]:
    path = Path(root) / STATE
    if not path.is_file():
        return {"day": _today(), "goals": [], "lessons": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"day": _today(), "goals": [], "lessons": []}
    return data if isinstance(data, dict) else {"day": _today(), "goals": [], "lessons": []}


def save(root: Path, state: Dict[str, Any]) -> None:
    path = Path(root) / STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def goals() -> List[Dict[str, str]]:
    """Real work. The test names the result. The file does not contain the answer."""
    return [
        {
            "id": "packed_count",
            "file": "core/kernel/context_budget.py",
            "symbol": "packed_count",
            "test": (
                "from core.kernel.context_budget import packed_count\n"
                "def test_count():\n"
                "    assert packed_count('### a\\n### b\\n') == 2\n"
                "    assert packed_count('') == 0\n"
            ),
        },
        {
            "id": "fits_empty",
            "file": "core/kernel/context_budget.py",
            "symbol": "fits",
            "test": (
                "from core.kernel.context_budget import fits\n"
                "def test_empty():\n"
                "    assert fits('') is True\n"
            ),
        },
        {
            "id": "file_count",
            "file": "core/kernel/context_budget.py",
            "symbol": "file_count",
            "test": (
                "from core.kernel.context_budget import file_count\n"
                "def test_files():\n"
                "    assert file_count('### a.py\\n### b.py\\n') == 2\n"
                "    assert file_count('') == 0\n"
            ),
        },
        {
            "id": "is_over",
            "file": "core/kernel/context_budget.py",
            "symbol": "is_over",
            "test": (
                "from core.kernel.context_budget import is_over\n"
                "def test_over():\n"
                "    assert is_over('x' * 10000) is True\n"
                "    assert is_over('') is False\n"
            ),
        },
        {
            "id": "budget_of",
            "file": "core/kernel/context_budget.py",
            "symbol": "budget_of",
            "test": (
                "from core.kernel.context_budget import budget_of\n"
                "def test_budget():\n"
                "    assert budget_of(8192) == 7200\n"
                "    assert budget_of(100) >= 800\n"
            ),
        },
    ]


def recall(root: Path) -> str:
    """The last thing that worked, or the last tool trace."""
    state = load(root)
    lessons = [str(item) for item in (state.get("lessons") or [])]
    for item in reversed(lessons):
        if "trace" in item or "passed" in item:
            return item
    return lessons[-1] if lessons else ""


# Ladder generator: after the fixed list and the learn.py ladder, seed goals from
# repo state. Each package gets its own id prefix so equal stems never collide.
# core/agent (the writer's own brain) and scripts/ are never seeded.
SEED_DIRS = (("core/kernel", "describe_"), ("core/loop", "describe_loop_"), ("core/spine", "describe_spine_"))


def describe_goal(rel_dir: str, prefix: str, name: str) -> Dict[str, str]:
    mod = rel_dir.replace("/", ".") + "." + name
    return {
        "id": f"{prefix}{name}",
        "file": f"{rel_dir}/{name}.py",
        "symbol": "describe",
        "test": (
            f"from {mod} import describe\n"
            "def test_describe():\n"
            f"    assert describe() == '{name}'\n"
        ),
    }


def describe_allowed(root: Optional[Path] = None) -> bool:
    """Batch 12: describe_* seeding is filler (a constant test, 76 of the 101 ids in sota.json).
    ETHER_SOTA_DESCRIBE=0 (the host default, config/host_defaults.json) keeps it off even when
    ETHER_SOTA_LEGACY=1 brings the legacy ladder back; unset = the batch 1-11 legacy behaviour.
    Batch 14: with a root, seeding also stops once non-real goals already fill their capped share of the score."""
    if os.getenv("ETHER_SOTA_DESCRIBE", "1") == "0":
        return False
    if root is None or filler_share() >= 1.0:
        return True
    sc = score([str(g) for g in (load(root).get("goals") or [])])
    return sc["filler"] + sc["ladder"] < sc["nonreal_allowed"]


# Batch 14: host keeps whose edit was a stub (keep audit, docs/BATCH12C.md, docs/BATCH14.md). The files were
# restored (e6d30aa2a7 and batch 14), so these ids are not progress.
REVERTED_KEEPS = frozenset({
    "fix_test_offbox_register_does_not_stamp_alive",   # 0d08f1522e scripts/runner_register.py register()
    "fix_test_spawn_writer_observe",                   # db94d13d9a scripts/ether_app.py spawn_writer()
    "fix_test_pipeline_plan_failure",                  # a7424b5a32 core/registry.py
    "fix_test_evolve_cycle_does_not_write_attach",     # 9ac3bf84e4 scripts/ether_evolve.py
    "lint_F821_verify_VerificationHandler_run",        # d0ce13e38e core/loop/handlers/verify.py
})
REAL_PREFIXES = ("fix_test_", "lint_", "refactor_")


def filler_share() -> float:
    """ETHER_SOTA_FILLER_SHARE: the most of the SOTA score that filler + legacy-ladder goals may make up
    (code 1.0 = uncapped, the batch 1-13 count; host 0.2)."""
    try:
        return min(1.0, max(0.0, float(os.getenv("ETHER_SOTA_FILLER_SHARE", "1.0"))))
    except ValueError:
        return 1.0


def score(goal_ids: List[str], share: Optional[float] = None, reverted: Optional[set] = None) -> Dict[str, Any]:
    """Batch 14: composition of sota.json "goals" and the capped score. real = fix_test / lint / refactor keeps
    that were not reverted; filler = describe_* and the constant ids; ladder = the legacy fixed list / learn.py
    ladder (spoiler prompts). Non-real goals count up to `share` of the score; reverted keeps count 0."""
    from core.agent.goal_quality import filler_id

    share = filler_share() if share is None else share
    bad = REVERTED_KEEPS if reverted is None else reverted
    ids = list(dict.fromkeys(str(g) for g in goal_ids))
    comp = {"filler": 0, "ladder": 0, "real": 0, "reverted": 0}
    for g in ids:
        if g in bad:
            comp["reverted"] += 1
        elif filler_id(g):
            comp["filler"] += 1
        elif g.startswith(REAL_PREFIXES):
            comp["real"] += 1
        else:
            comp["ladder"] += 1
    nonreal = comp["filler"] + comp["ladder"]
    allowed = nonreal if share >= 1.0 else int(share / (1.0 - share) * comp["real"]) if share > 0 else 0
    counted = min(nonreal, allowed)
    total = comp["real"] + counted + (comp["reverted"] if share >= 1.0 else 0)
    return {"ids": len(ids), **comp, "share_cap": share, "nonreal_allowed": allowed, "nonreal_counted": counted,
            "score": total, "real_share": round(comp["real"] / total, 4) if total else 0.0}


def generate(root: Path, done: set, failed: set) -> Dict[str, str] | None:
    """When the fixed list and the ladder are done, pick the next module with no describe."""
    if not describe_allowed(root):
        return None
    for rel_dir, prefix in SEED_DIRS:
        pkg = Path(root) / rel_dir
        if not pkg.is_dir():
            continue
        for path in sorted(pkg.glob("*.py")):
            name = path.stem
            goal_id = f"{prefix}{name}"
            if goal_id in done or goal_id in failed or name.startswith("_"):
                continue
            body = path.read_text(encoding="utf-8", errors="ignore")
            if "def describe" in body:
                continue
            return describe_goal(rel_dir, prefix, name)
    return None


def seed_depth(root: Path) -> int:
    """How many repo-state goals generate() can still hand out (for host_main.json)."""
    if not legacy_allowed() or not describe_allowed(root):
        return 0
    state = load(root)
    done = {str(item) for item in (state.get("goals") or [])}
    failed = {str(item) for item in (state.get("skipped") or [])}
    n = 0
    for rel_dir, prefix in SEED_DIRS:
        pkg = Path(root) / rel_dir
        for path in sorted(pkg.glob("*.py")) if pkg.is_dir() else []:
            gid = f"{prefix}{path.stem}"
            if path.stem.startswith("_") or gid in done or gid in failed:
                continue
            if "def describe" not in path.read_text(encoding="utf-8", errors="ignore"):
                n += 1
    return n


def _defines(root: Path, rel: str, symbol: str) -> bool:
    path = Path(root) / rel
    if not path.is_file():
        return False
    body = path.read_text(encoding="utf-8", errors="ignore")
    return f"def {symbol}(" in body


def goal_site(goal_id: str) -> tuple | None:
    """(file, symbol) for a known goal id, else None."""
    for item in goals():
        if item["id"] == goal_id:
            return item["file"], item["symbol"]
    from core.agent.learn import LADDER

    if goal_id in LADDER:
        return LADDER[goal_id]
    site = _describe_site(goal_id)
    return (site[0] + f"/{site[2]}.py", "describe") if site else None


def _describe_site(goal_id: str) -> tuple | None:
    """(rel_dir, prefix, name) for a describe goal id; longest prefix wins."""
    for rel_dir, prefix in sorted(SEED_DIRS, key=lambda x: -len(x[1])):
        if goal_id.startswith(prefix) and len(goal_id) > len(prefix):
            return rel_dir, prefix, goal_id[len(prefix):]
    return None


def lost_kept(root: Path, state: Dict[str, Any] | None = None) -> List[str]:
    """Goals sota.json calls kept whose function is not in the file on disk.

    The honest gate kept them once, but the edit never reached this tree (lost to
    a reset or a failed publish). They go back in the queue; the gate decides again.
    """
    state = state if state is not None else load(root)
    lost: List[str] = []
    from core.agent.goal_quality import filler_id

    for goal_id in [str(item) for item in (state.get("goals") or [])]:
        if filler_id(goal_id) and not legacy_allowed():
            continue  # retired filler is never requeued (it would re-add junk)
        site = goal_site(goal_id)
        if site is None:
            continue
        rel, symbol = site
        if not (Path(root) / rel).is_file():
            continue
        if not _defines(root, rel, symbol):
            lost.append(goal_id)
    return lost


def _requeue(root: Path, goal_id: str) -> Dict[str, str] | None:
    for item in goals():
        if item["id"] == goal_id:
            return item
    site = _describe_site(goal_id)
    if site is not None and describe_allowed(root):
        return {**describe_goal(*site), "requeued": "lost_kept"}
    return None


def legacy_allowed() -> bool:
    """The fixed list, the learn.py ladder and describe() seeding. Every one of their
    prompts holds the answer (spoiler) or their test checks a constant, so with the
    goal-quality guard on (default) they are retired. ETHER_SOTA_LEGACY=1 brings them back."""
    from core.agent.goal_quality import guard_enabled

    return os.getenv("ETHER_SOTA_LEGACY") == "1" or not guard_enabled()


def next_goal(root: Path, skip: Any = ()) -> Dict[str, Any] | None:
    """Real goals (failing tests, lint) first, then refactors (flag), then legacy (flag)."""
    from core.agent import goal_source

    if goal_source.enabled():
        real = goal_source.next_real(root, skip=skip)
        if real is not None:
            return real
    try:
        from core.agent import refactor

        if refactor.enabled():
            item = refactor.next_refactor(root, skip=skip)
            if item is not None:
                return item
    except Exception:
        pass
    if not legacy_allowed():
        return None
    return legacy_next_goal(root)


def legacy_next_goal(root: Path) -> Dict[str, str] | None:
    state = load(root)
    lost = set(lost_kept(root, state))
    done = {str(item) for item in (state.get("goals") or [])} - lost
    lessons = [str(item) for item in (state.get("lessons") or [])]
    failed = set(str(item) for item in (state.get("skipped") or []))
    failed.discard("find_fits")
    failed.update(
        name
        for name in {item.split(" ", 1)[-1].split(":", 1)[0] for item in lessons}
        if sum(item.endswith(f"{name}: no edit") or item.endswith(f"{name}: tests failed") for item in lessons) >= 1
    )
    for item in goals():
        if item["id"] not in done and item["id"] not in failed:
            return item
    from core.agent.learn import next_from

    # A skipped rung must not block the rungs after it. Passing only `done`
    # made next_from return the first skipped rung (find_clamp), which was then
    # dropped, so the ladder never reached find_add and the tick said
    # "queue empty" while host_main showed next_goal: find_add.
    learned = next_from(root, done | failed)
    if learned is not None and learned["id"] not in failed:
        return learned
    for goal_id in sorted(lost - failed):
        item = _requeue(root, goal_id)
        if item is not None:
            return item
    return generate(root, done, failed)


def edit(root: Path, rel: str, old: str, new: str) -> Dict[str, Any]:
    path = (Path(root) / rel).resolve()
    try:
        path.relative_to(Path(root).resolve())
    except ValueError:
        return {"ok": False, "reason": "outside the repo"}
    if not path.is_file() or not old or old == new:
        return {"ok": False, "reason": "patch needs one file and a change"}
    body = path.read_text(encoding="utf-8")
    if body.count(old) != 1:
        return {"ok": False, "reason": "old text must match once"}
    path.write_text(body.replace(old, new, 1), encoding="utf-8")
    return {"ok": True}


def revert(root: Path, rel: str, body: str) -> None:
    (Path(root) / rel).write_text(body, encoding="utf-8")


def test(root: Path, code: str) -> Dict[str, Any]:
    ws = Path(root) / "sota_ws"
    if ws.exists():
        import shutil
        shutil.rmtree(ws)
    ws.mkdir()
    (ws / "tests").mkdir()
    (ws / "tests" / "test_goal.py").write_text(code, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q", "--tb=line"],
        cwd=str(ws),
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "PYTHONPATH": str(root)},
    )
    return {"ok": proc.returncode == 0, "tail": ((proc.stdout or "") + (proc.stderr or ""))[-300:]}


def remember(root: Path, goal: str, lesson: str, *, kept: bool, file: str = "") -> None:
    state = load(root)
    if kept and goal not in (state.get("goals") or []):
        state.setdefault("goals", []).append(goal)
    if kept and file:
        files = [str(item) for item in (state.get("files") or [])]
        if file not in files:
            files.append(file)
        state["files"] = files[-20:]
    lessons = [str(item) for item in (state.get("lessons") or [])]
    line = f"{_today()} {goal}: {lesson}"[:240]
    if line not in lessons:
        lessons.append(line)
    state["lessons"] = lessons[-8:]
    if not kept and ("failed" in lesson or "no edit" in lesson):
        skipped = [str(item) for item in (state.get("skipped") or [])]
        if goal not in skipped:
            skipped.append(goal)
        state["skipped"] = skipped[-40:]
    state["day"] = _today()
    state["last"] = {"goal": goal, "kept": kept, "file": file, "ts": datetime.now(timezone.utc).isoformat()}
    save(root, state)


_INFRA_ERRORS = (ConnectionError, TimeoutError, OSError)


def _guard(ask: Callable[..., str], seen: Dict[str, Any]) -> Callable[..., str]:
    """Record an infra outage with HTTP status + sanitized body snippet (Batch 27)."""

    def wrapped(prompt: str, n: int = 240, **kw: Any) -> str:
        try:
            return ask(prompt, n=n, **kw)
        except _INFRA_ERRORS as exc:
            try:
                from core.agent.ollama_heal import error_details

                info = error_details(exc)
                seen.setdefault("error", info["summary"])
                if info.get("status") is not None:
                    seen.setdefault("status", info["status"])
                if info.get("detail"):
                    seen.setdefault("detail", info["detail"])
            except Exception:
                seen.setdefault("error", type(exc).__name__)
            raise

    try:
        from core.agent.sampling import accepts_temperature

        wrapped.accepts_temperature = accepts_temperature(ask)  # type: ignore[attr-defined]
    except Exception:
        wrapped.accepts_temperature = False  # type: ignore[attr-defined]
    return wrapped


def _infra(goal: Dict[str, str], seen: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": False,
        "honest": True,
        "infra": True,
        "goal": goal["id"],
        "note": f"infra: {seen.get('error')}",
    }
    if seen.get("status") is not None:
        out["http_status"] = seen["status"]
    return out


def _real_dry(root: Path) -> bool:
    """Batch 10 item 5f: planted goals only when no real goal is selectable at all (ignoring this
    tick's skip list). A planted mix while real goals remain lowers real kept per GPU-hour
    (docs/SWARM_DESIGN.md option 5)."""
    from core.agent import goal_source as gs

    if not gs.enabled():
        return True
    try:
        return int(gs.why_blocked(root).get("selectable") or 0) == 0
    except Exception:
        return False


def _one(root: Path, ask: Callable[..., str], skip: Any = ()) -> Dict[str, Any]:
    """One attempt. The honest gate's outcome trains the existing bandit."""
    try:
        goal = next_goal(root, skip=skip)
    except Exception:
        goal = None
    if goal is None:
        from core.agent import planted

        if planted.enabled() and _real_dry(root):  # batch 9: real pool dry -> one validated planted bug, scratch copy only
            return planted.attempt(root, ask)
    try:
        from core.agent.outcome import choose, record

        pick = choose(root, goal=goal)
    except Exception:
        pick = None
    t0 = time.monotonic()
    from core.agent import strategy_lab

    # batch 31: the attempt runs under the lab's knob values (one A/B experiment at a time, promoted winners)
    with strategy_lab.applied(root, goal, pick.trace if pick is not None else None):
        result = _attempt(root, ask, pick, skip, goal=goal)
    if pick is not None:
        pick.trace["secs"] = round(time.monotonic() - t0, 2)  # wall time: guard runs + model calls
    try:  # batch 27: cool poison goals after consecutive infra failures; clear on healthy completion
        from core.agent import infra_backoff

        gid_b = str(result.get("goal") or (goal or {}).get("id") or "")
        if infra_backoff.enabled() and gid_b:
            if result.get("infra"):
                result["infra_backoff"] = infra_backoff.record_infra(root, gid_b, str(result.get("note") or ""))
            elif result.get("note") != "queue empty":
                infra_backoff.clear_goal(root, gid_b)
    except Exception:
        pass
    if pick is not None and result.get("note") != "queue empty":
        try:
            row = record(root, pick, result)
            result["learn"] = {"arm": pick.arm, "bucket": pick.bucket, "kind": row.get("kind"),
                               "reward": row.get("reward"), "promote": row.get("promote")}
        except Exception as exc:
            result["learn_error"] = type(exc).__name__
    return result


def _swarm_gate(root: Path, goal: Dict[str, Any], trace: Dict[str, Any]) -> Dict[str, Any]:
    """Batch 12b item 2: {} unless ETHER_SWARM_GATE=1 and the swarm critics rejected this reply."""
    try:
        from core.agent import swarm

        if not swarm.gate_on():
            return {}
        sh = trace.get("swarm_shadow")
        if isinstance(sh, dict):
            rejected, why = bool(sh.get("would_reject")), str(sh.get("why") or "")
        elif isinstance(trace.get("swarm"), dict):
            sw = trace["swarm"]
            rejected = int(sw.get("k") or 0) > 0 and int(sw.get("valid") or 0) == 0
            whys = [w for w in (sw.get("why") or []) if w]
            why = whys[picked_idx(sw)] if whys else "no valid candidate"
        else:
            return {}
        if not rejected:
            return {}
        dec = swarm.gate_decision(root, why)
        trace["swarm_gate"] = dec
        return dec
    except Exception as exc:
        trace["swarm_gate"] = {"skipped": False, "error": type(exc).__name__}
        return {}


def picked_idx(sw: Dict[str, Any]) -> int:
    whys = sw.get("why") or []
    return min(max(0, int(sw.get("picked") or 0)), max(0, len(whys) - 1))


def _lsp_pregate(root: Path, goal: Dict[str, Any], applied: Dict[str, Any], trace: Dict[str, Any]) -> List[str]:
    """Batch 10 item 4 (ETHER_LSP_PREGATE=1): error diagnostics the edit adds, [] = go to the gate.
    No server / timeout / any failure = [] (the honest gate decides). Default off."""
    try:
        from core.agent import lsp_client

        if not lsp_client.pregate_on():
            return []
        after_text = (Path(root) / goal["file"]).read_text(encoding="utf-8")
        res = lsp_client.pregate(root, goal["file"], applied.get("original") or "", after_text)
        trace["lsp_pregate"] = {k: res.get(k) for k in ("ok", "skipped", "n_before", "n_after") if k in res}
        return [] if res.get("ok", True) else [str(a) for a in (res.get("added") or ["error diagnostics"])]
    except Exception as exc:
        trace["lsp_pregate"] = {"ok": True, "skipped": type(exc).__name__}
        return []


def _keep_struct(root: Path, goal: Dict[str, Any], originals: Dict[str, str], trace: Dict[str, Any],
                 croot: Optional[Path] = None) -> str:
    """Batch 12c fix 2: '' or why the edit is a deletion / stub / state break (ETHER_KEEP_STRUCT)."""
    from core.agent import keep_guard

    if not keep_guard.struct_on():
        return ""
    whys: List[str] = []
    for rel, original in originals.items():
        try:
            after = (Path(croot or root) / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        res = keep_guard.structural(original, after, goal, rel=rel)
        if res.get("asked") and res.get("reasons"):
            trace["keep_struct_asked"] = res["reasons"][:3]
        if not res["ok"]:
            whys += res["reasons"]
    if whys:
        trace["keep_struct"] = whys[:5]
        keep_guard.note_reject(root, "struct", str(goal.get("id") or ""), "; ".join(whys))
    return "; ".join(whys)


def _keep_check(root: Path, goal: Dict[str, Any], originals: Dict[str, str], verdict: Dict[str, Any],
                trace: Dict[str, Any], croot: Optional[Path] = None) -> Dict[str, Any]:
    """Batch 12c fix 1: dependents + smoke, parent vs edit, clean env (ETHER_KEEP_GUARD). Returns the
    verdict, turned into a reject on any new failing test id, a timeout or missing results."""
    from core.agent import keep_guard

    if not verdict.get("ok") or not keep_guard.guard_on():
        return verdict
    try:
        kg = keep_guard.check(Path(croot or root), goal, originals)
    except Exception as exc:  # a guard that cannot run is a reject, never a silent pass
        kg = {"ok": False, "why": f"keep guard error: {type(exc).__name__}", "new": [], "n_new": 0}
    trace["keep_guard"] = {k: kg.get(k) for k in ("ok", "why", "n_new", "suite_n_files", "n_tests", "secs")}
    if kg["ok"]:
        trace["_keep_guard_full"] = kg  # suite + parent failures for the ledger; popped by _keep_record
        return verdict
    keep_guard.note_reject(root, "dependents", str(goal.get("id") or ""), kg.get("why") or "")
    return {**verdict, "ok": False, "keep_guard": kg.get("why") or "rejected", "regressions": list(kg.get("new") or []),
            "n_regressions": int(kg.get("n_new") or 0), "tail": kg.get("why") or ""}


def _promote(root: Path, croot: Path, rels: List[str], goal: Dict[str, Any]) -> Dict[str, Any]:
    """Batch 13: a kept scratch-tree edit becomes one host commit in the live checkout (journaled)."""
    from core.agent import attempt_tree

    try:
        return attempt_tree.promote(root, croot, rels, str(goal.get("id") or ""))
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def _keep_record(root: Path, goal: Dict[str, Any], originals: Dict[str, str], pick: Any,
                 trace: Dict[str, Any]) -> None:
    """Batch 12c fix 3: the kept edit goes to the ledger the next pass audits (ETHER_KEEP_AUDIT)."""
    from core.agent import keep_guard

    if not keep_guard.audit_on():
        trace.pop("_keep_guard_full", None)
        return
    try:
        keep_guard.record_keep(root, goal, originals, pick, trace.pop("_keep_guard_full", None))
    except Exception as exc:
        trace["keep_ledger_error"] = type(exc).__name__


def _attempt_real(root: Path, ask: Callable[..., str], goal: Dict[str, Any], pick: Any,
                  seen: Dict[str, str]) -> Dict[str, Any]:
    """Failing test / lint goal. Batch 13: edited and gated in a scratch worktree (ETHER_ATTEMPT_WORKTREE)."""
    from core.agent import attempt_tree

    trace: Dict[str, Any] = pick.trace if pick is not None else {}
    with attempt_tree.scratch(Path(root), trace) as croot:
        return _attempt_real_in(Path(root), Path(croot), ask, goal, pick, seen)


def _one_more_try(i: int, tries: int) -> int:
    """Batch 18: the reply-retry gets one try beyond the planned ones only when this was the last planned try."""
    return tries + 1 if i + 1 >= tries else tries


def _attempt_real_in(root: Path, croot: Path, ask: Callable[..., str], goal: Dict[str, Any], pick: Any,
                     seen: Dict[str, str]) -> Dict[str, Any]:
    """Unspoiled prompt, tool edit, target + regression gate. Code is read / edited / gated in croot,
    host state lives in root (they are the same path for an in-place attempt)."""
    from core.agent import goal_source as gs
    from core.agent.goal_quality import check

    trace: Dict[str, Any] = pick.trace if pick is not None else {}
    root = Path(root)
    base = {"goal": goal["id"], "kind": goal["kind"], "file": goal["file"]}
    if goal["kind"] == "fix_test" and (goal.get("targets") or goal.get("alt_targets")):
        from core.agent import multi_edit

        if multi_edit.enabled():
            tries_so_far = int((gs.load_index(root).get("tries") or {}).get(goal["id"], 0))
            places = multi_edit.trim_to_fit(root, goal, multi_edit.targets_of(goal, tries_so_far))
            if places:
                return _attempt_multi(root, ask, goal, pick, seen, places, croot=croot)
            if goal.get("targets"):
                gs.mark(root, goal["id"], kept=False)
                return {**base, "ok": False, "honest": True, "note": "rejected: places exceed the reply cap"}
        elif goal.get("targets"):
            return {**base, "ok": False, "honest": True, "note": "multi goal: ETHER_MULTI_EDIT off"}
    n_aborts = gs.aborts_of(root, goal["id"])
    full = gs.guard_suite(croot, goal)
    try:
        from core.agent import impact as _impact

        if _impact.LAST:
            trace["impact"] = dict(_impact.LAST)  # batch 21: selection mode, completeness, sizes
    except Exception:
        pass
    suite = gs.trim_suite(croot, goal, full, n_aborts)
    if len(suite) < len(full):
        trace["suite_trimmed"] = [len(full), len(suite)]
    if goal["kind"] == "lint" and gs.lint_clear(croot, goal):
        # batch 18: the lint check needs no baseline (it cost a full guard-suite run before; 345 s on the host)
        gs.mark(root, goal["id"], kept=True)
        return {**base, "ok": True, "honest": True, "note": "already present", "resolved": "lint_clear"}
    from core.agent import gate_stages

    lazy = None
    if gate_stages.lazy_applies(goal, suite, n_aborts):
        # batch 17: the baseline runs only if the edit passes its target stage (most candidates never do)
        lazy = gate_stages.LazyBaseline(root, croot, suite, aborts=n_aborts, trace=trace)
        before: Dict[str, Any] = {"status": {}, "tamper": None}
        baseline = lazy.view()  # stands in for the status in the duplicate-edit hash only
        aborted = ""
    else:
        t_base = time.monotonic()
        before = gate_stages.baseline(root, croot, suite, aborts=n_aborts, trace=trace)  # batch 16: cached per tree
        trace["t_baseline_s"] = round(time.monotonic() - t_base, 2)
        baseline = before["status"]
        aborted = gs.baseline_abort(before)
    if aborted:
        # batch 9 (W6): an empty or timed-out baseline used to switch the regression check off
        # (regressions({}, after) == []). Abort instead: nothing kept, no model call.
        # batch 10 item 0: not a model attempt -> no try spent, backoff + longer timeout + trimmed suite next time.
        if aborted == gs.DEADLINE_ABORT:  # batch 12: the pass ran out of time; the goal is not to blame
            return {**base, "ok": False, "honest": True, "note": "gate aborted: " + aborted, "gate_abort": aborted}
        row = gs.mark_abort(root, goal["id"], aborted, before)
        return {**base, "ok": False, "honest": True, "note": "gate aborted: " + aborted, "gate_abort": aborted,
                "abort_n": row["n"], "timeout_s": before.get("timeout_s"), "suite_n_files": len(suite)}
    if lazy is None and goal["kind"] == "fix_test" and baseline.get(goal["nodeid"]) == "pass":
        gs.mark(root, goal["id"], kept=True)
        return {**base, "ok": True, "honest": True, "note": "already present", "resolved": "already_passing"}
    if goal["kind"] == "lint" and gs.lint_clear(croot, goal):
        gs.mark(root, goal["id"], kept=True)
        return {**base, "ok": True, "honest": True, "note": "already present", "resolved": "lint_clear"}
    try:
        from core.agent.bandit import factored_behaviour
        from core.learning import arm_behaviour

        behaviour = (factored_behaviour(pick.arm) or arm_behaviour(pick.arm)) if pick is not None else None
        if pick is not None and pick.arm == "exemplar":
            from core.agent import exemplars

            behaviour = exemplars.behaviour()
    except Exception:
        behaviour = None
    shown: List[Dict[str, Any]] = []
    try:
        from core.agent import exemplars

        if getattr(behaviour, "use_exemplars", False):
            shown = exemplars.retrieve(root, goal, k=1)
        elif exemplars.show_on(goal):
            # batch 12: every fix_test prompt gets up to ETHER_EXEMPLAR_K gate-kept diffs (never this goal's)
            shown = exemplars.retrieve(root, goal, k=exemplars.show_k())
    except Exception:
        shown = []
    mem: Dict[str, Any] = {}
    try:  # batch 20: experience memory v2 with a deterministic per-attempt A/B arm (ETHER_MEMORY_V2 / _AB)
        from core.agent import experience

        if experience.enabled():
            tb0 = int((gs.load_index(root).get("tries") or {}).get(goal["id"], 0))
            mem = experience.select(root, goal, tb0)
            trace["mem_ab"] = mem["arm"]
            shown = []  # v2 replaces v1's show; the control arm gets no memory at all
    except Exception as exc:
        trace["mem_error"] = type(exc).__name__
        mem = {}
    try:
        from core.agent.bandit import tries_for

        tries = tries_for(pick.arm) if pick is not None else 1
    except Exception:
        tries = 2 if (pick is not None and pick.arm == "repair_heavy") else 1
    feedback = ""
    last: Dict[str, Any] = {}
    trace["spoiler"] = False
    from core.agent import sampling

    tries_before = int((gs.load_index(root).get("tries") or {}).get(goal["id"], 0))
    if sampling.dedup_retry_on() and tries_before > 0 and not feedback:
        try:  # batch 24: seed prior attempt failure note so T=0.0 retries do not repeat identical replies
            from core.agent.outcome import trajectories

            pf = sampling.prior_feedback(trajectories(root), goal["id"])
            if pf:
                feedback = pf
                trace["prior_feedback"] = True
        except Exception:
            pass
    from core.agent.tree_guard import TreeGuard
    from core.agent import pillars

    tree = TreeGuard(croot).begin()  # batch 9: every path the attempt touches is checked and restored
    from core.agent import span_edit

    reprompted = False
    regression_retried = False
    trunc_retried = False  # batch 18: one bigger-cap retry after a cut-off / unparseable reply
    pregate_retried = False  # batch 25: one fast mypy/ruff pre-gate self-repair call
    session_fails: List[Dict[str, str]] = []  # batch 28: compact failed diffs for ETHER_DUP_AVOID_DIFF
    dup_temps: List[float] = []  # batch 31: temperatures whose replies were duplicates in this attempt
    dup_extra = False  # batch 31: one extra try after a dedup skip
    cap_mult = 1.0
    from core.agent import reply_repair

    i = -1
    while i + 1 < tries:
        i += 1
        if goal.get("span"):
            # batch 15: re-anchor the span on the code this try edits (croot, after any earlier revert)
            goal, rb = span_edit.rebase(croot, goal, fits=lambda g: gs.fits_reply(croot, g))
            trace.setdefault("span_rebase", []).append(rb.get("rebase"))
        eff_feedback = feedback
        if sampling.dup_avoid_diff_on() and (tries_before > 0 or session_fails):
            try:
                from core.agent.outcome import trajectories as _tr_dup

                fdb = sampling.failed_diff_block(_tr_dup(root), str(goal.get("id") or ""), extra=session_fails)
                if fdb:
                    eff_feedback = (fdb + "\n" + eff_feedback).strip() if eff_feedback else fdb
                    trace["dup_avoid_diff"] = True
            except Exception:
                pass
        prompt = gs.build_prompt(root, goal, behaviour, feedback=eff_feedback, exemplar=shown, code_root=croot,
                                 memory=mem or None)
        if shown and gs.EXEMPLAR_HEAD in prompt:
            trace["exemplar"] = shown[0].get("id")
            trace["exemplar_n"] = prompt.count(gs.EXEMPLAR_HEAD)
        if mem:
            trace["mem_shown"] = int(gs.LAST_MEMORY.get("rows") or 0)
            trace["mem_avoid"] = int(gs.LAST_MEMORY.get("rules") or 0)
            trace["mem_chars"] = int(gs.LAST_MEMORY.get("chars") or 0)
            if trace["mem_shown"] and mem.get("rows"):
                trace["exemplar"] = mem["rows"][0].get("id")  # note_use counts it on a keep
        try:
            current = (croot / goal["file"]).read_text(encoding="utf-8", errors="ignore")
        except Exception:
            current = ""
        q = check(goal, prompt, current)
        trace["spoiler"] = trace["spoiler"] or "spoiler" in q["reasons"]
        trace["prompt_chars"] = len(prompt)
        if not q["ok"]:
            gs.mark(root, goal["id"], kept=False)
            return {**base, "ok": False, "honest": True, "note": "rejected: " + ",".join(q["reasons"])}
        t_model = time.monotonic()
        t_model_wall = time.time()
        try:  # batch 25: read-only CPU prefetch for next goal overlaps the ~36 s GPU call
            from core.agent import prefetch as _prefetch

            if i == 0 and _prefetch.enabled():
                _prefetch.start(root, skip=(goal["id"],))
        except Exception:
            pass
        try:
            from core.agent.react import react

            n_reply = gs.reply_tokens(croot, goal)
            if cap_mult > 1.0:
                n_reply = max(n_reply, min(reply_repair.retry_max(), int(n_reply * cap_mult)))
            trace["reply_cap"] = n_reply
            temp = sampling.temp_for(tries_before + i)  # 0.0 unless ETHER_SAMPLE_TEMP is set
            from core.agent import temp_policy

            temp = temp_policy.apply(root, goal, temp, trace)  # batch 12b: hot only as a bounded probe
            if temp <= 0.0 and sampling.dup_temp_escape_on():  # batch 27: break T=0.0 duplicate-reply loops
                dup_prev = bool(trace.get("dedup_skipped")) or (
                    tries_before > 0 and sampling.had_dup_miss(root, str(goal.get("id") or ""))
                )
                if dup_prev:
                    esc = sampling.dup_escape_temp()
                    temp = temp_policy.capped(esc) if temp_policy.hot_max() > 0 else esc
                    trace["dup_temp_escape"] = temp
            if sampling.dedup_escalate_on():  # batch 31: hotter than every temperature that duplicated
                ph = sampling.prompt_hash(prompt)
                trace["prompt_hash"] = ph
                want = sampling.escalate_temp(dup_temps)
                if not dup_temps and temp <= 0.0 and tries_before > 0:
                    try:
                        from core.agent.outcome import trajectories as _tr_ph

                        if sampling.prompt_failed_cold(_tr_ph(root), str(goal.get("id") or ""), ph):
                            want = sampling.dup_escape_temp()
                            trace["prompt_repeat"] = True
                    except Exception:
                        pass
                if want > temp:
                    temp = want
                    trace["dup_temp_escalate"] = temp
            ask_i = sampling.with_temp(ask, temp)
            trace["temp"] = temp if ask_i is not ask else 0.0
            from core.agent import swarm
            from core.agent import reply_format

            reply_format.set_call(goal)  # batch 20: format lock options for this goal's model calls
            if reply_format.CALL:
                trace["reply_format"] = reply_format.CALL["mode"]
            if swarm.enabled():
                # batch 10 item 5: K serialized proposals, CPU-screened in parallel; the best one is gated
                def _gen(a: Callable[..., str], p: str, m: int) -> str:
                    r = react(a, root, p, turns=2, n=m)
                    trace["tools"] = ["search"] if r.get("used") else trace.get("tools", [])
                    return r.get("text") or ""

                trace["tools"] = []
                sw = swarm.propose(root, goal, ask, prompt, n_reply, temp, current, baseline, generate=_gen)
                text = sw["text"]
                trace["swarm"] = sw["trace"]
            else:
                row = react(ask_i, root, prompt, turns=2, n=n_reply)
                text = row.get("text") or ""
                trace["tools"] = ["search"] if row.get("used") else []
                if swarm.record_on() and text.strip():
                    # batch 10 item 5c: shadow critics; the same reply goes to the gate regardless
                    trace["swarm_shadow"] = swarm.shadow(root, goal, text, current, baseline)
        except Exception as exc:
            if seen:
                return _infra(goal, seen)
            return {**base, "ok": False, "honest": False, "error": str(exc)[:200]}
        finally:
            try:
                from core.agent import reply_format as _rf

                _rf.clear()
            except Exception:
                pass
        trace["t_model_s"] = round(float(trace.get("t_model_s") or 0.0) + time.monotonic() - t_model, 2)
        cut = reply_repair.truncated_since(t_model_wall)
        if cut is not None:
            trace["reply_truncated"] = bool(trace.get("reply_truncated")) or cut
        if seen and not text.strip():
            return _infra(goal, seen)
        trace["reply"] = text[-200:]
        edit = gs.extract_edit(text, goal, repair=reply_repair.enabled())
        if gs.LAST_REPAIR.get("kind"):
            trace["reply_repair"] = gs.LAST_REPAIR["kind"]  # batch 18: a repaired function reply
        if not edit["function"] and not edit["assigns"] and not edit.get("span"):
            want = ("`%s = ...`" if goal.get("symbol_kind") == "assign" else "complete function `def %s`")
            feedback = "no " + want % goal["symbol"].split(".")[-1] + " in the reply"
            if goal.get("span"):
                feedback = "no replacement lines for the marked window in the reply"
            last = {**base, "ok": False, "honest": False, "note": "no function"}
            started = ("def " + goal["symbol"].split(".")[-1] + "(") in text
            if not trunc_retried and reply_repair.retry_on() and (cut or started):
                # batch 18: the reply began the function but it never parsed (or Ollama said it hit num_predict):
                # one retry with a bigger reply cap, still one model call at a time
                trunc_retried, cap_mult = True, reply_repair.retry_mult()
                tries = _one_more_try(i, tries)
                trace["reply_retry"] = "cut" if cut else "unparseable"
                feedback = ("your reply was cut off or did not parse; reply again with the COMPLETE code, "
                            "nothing else")
            continue
        trace["reply_hash"] = sampling.edit_hash(edit)
        trace["file_hash"] = sampling.file_hash(current, baseline)
        gate = _swarm_gate(root, goal, trace)
        if gate.get("skipped"):
            # batch 12b item 2: the critic would reject, and it has never rejected a kept edit; the expensive
            # test gate is not run for this candidate (nothing was applied, nothing to revert)
            feedback = "swarm critic: " + str(gate.get("why") or "rejected")
            last = {**base, "ok": False, "honest": False, "note": "swarm blocked: " + str(gate.get("why") or "")[:60]}
            continue
        if sampling.dedup_on() and sampling.reverted_before(root, goal["id"], trace["reply_hash"], trace["file_hash"]):
            # the gate already reverted this exact edit on this exact file: reuse its verdict, skip the run
            trace["dedup_skipped"] = True
            feedback = "your reply repeated an edit that already failed the tests; write a different fix"
            last = {**base, "ok": False, "honest": False, "note": "duplicate reply"}
            if sampling.dedup_escalate_on():
                dup_temps.append(float(trace.get("temp") or 0.0))
                trace["dup_n"] = int(trace.get("dup_n") or 0) + 1
                if not dup_extra:  # the gate never ran: one more (hotter) try instead of ending the attempt
                    dup_extra = True
                    tries = _one_more_try(i, tries)
                    trace["dup_extra_try"] = True
            continue
        cross_edits: List[Dict[str, Any]] = []
        cross_sec: Optional[Dict[str, str]] = None
        cross_sil = 0
        try:  # batch 26: optional 2-file type_check edit when reply uses # FILE: headers
            from core.agent import cross_file_type as _cft
            from core.agent import type_goals as _tg

            if _cft.enabled() and "# FILE:" in (text or ""):
                cross_sec = _cft.callee_target(croot, goal)
                if cross_sec is not None:
                    cand = _cft.extract_two(text, goal, cross_sec, repair=reply_repair.enabled())
                    if len(cand) == 2:
                        cross_edits = cand
                        cross_sil = _tg.silencers(_tg._func_text(croot, cross_sec["file"], cross_sec["symbol"]))
        except Exception:
            cross_edits = []
        allowed_files = [e["file"] for e in cross_edits] if cross_edits else [goal["file"]]
        if lazy is not None:
            lazy.snapshot(allowed_files)  # batch 17/26: exact pre-edit bytes for all edited files
        if cross_edits:
            from core.agent import cross_file_type as _cft

            applied = _cft.apply_two(croot, cross_edits)
            trace["cross_file_type"] = [e["file"] for e in cross_edits]
        else:
            # batch 18: span repair is opted into by keyword only for span goals (a wrapped apply_edit keeps working)
            span_repair = {"repair": True} if goal.get("span") and reply_repair.enabled() else {}
            applied = gs.apply_edit(croot, goal, edit, **span_repair)
        if applied.get("repair"):
            trace["reply_repair"] = applied["repair"]  # batch 18: a repaired span window
        trace["edit_assigns"] = len(applied.get("assigns") or [])
        if applied.get("relocated"):
            trace["span_relocated"] = applied["relocated"]
        if not applied.get("ok"):
            feedback = str(applied.get("reason"))
            last = {**base, "ok": False, "honest": False, "note": "no edit: " + feedback}
            if feedback == "stale span" and not reprompted and span_edit.rebase_on():
                # batch 15: the code moved under the reply. One cheap re-prompt on the current text
                # instead of burning the attempt (nothing was applied; the gate is unchanged).
                reprompted = True
                tries += 1
                trace["stale_reprompt"] = True
                feedback = "the code changed while you answered; here is the current code, edit it"
            elif (feedback.startswith("syntax:") and not trunc_retried and reply_repair.retry_on()
                  and (cut or reply_repair.is_trunc_msg(feedback))):
                # batch 18: a cut-off reply that no repair could close: one retry with a bigger reply cap
                trunc_retried, cap_mult = True, reply_repair.retry_mult()
                tries = _one_more_try(i, tries)
                trace["reply_retry"] = "cut" if cut else "syntax"
                feedback = feedback + ": your reply was cut off; reply again with the complete code"
            continue
        try:  # batch 30: inject missing standard typing imports before pregate/struct/gate
            from core.agent import typing_imports as _ti

            if _ti.enabled():
                _ti_added = _ti.apply_to_files(croot, allowed_files)
                if _ti_added:
                    trace["typing_imports_added"] = _ti_added
        except Exception:
            pass
        try:  # batch 32: reject '# type: ignore' silencers or stubbed bodies on type_check edits before gate
            from core.agent import lint_hints as _lh

            if _lh.type_micro_enabled():
                _after_t = (croot / goal["file"]).read_text(encoding="utf-8", errors="ignore")
                _ts_bad = _lh.check_type_patch_sanity(applied.get("original") or "", _after_t, goal)
                if _ts_bad:
                    tree.restore()
                    feedback = "the edit " + "; ".join(_ts_bad) + "; fix the type cleanly without silencers"
                    last = {**base, "ok": False, "honest": False, "note": "type sanity blocked: " + "; ".join(_ts_bad)[:140]}
                    continue
        except Exception:
            pass
        if pillars.pregate_on():
            try:
                after_text = (croot / goal["file"]).read_text(encoding="utf-8")
            except OSError:
                after_text = ""
            pg = pillars.pregate(applied.get("original") or "", after_text)
            trace["pregate"] = pg
            if not pg["ok"]:
                # batch 9 item 9: the security gem rejects before the gate runs; nothing is kept
                tree.restore()
                feedback = "the edit adds " + ", ".join(pg["added"]) + "; fix the function without it"
                last = {**base, "ok": False, "honest": False, "note": "gem blocked: " + ", ".join(pg["added"])}
                continue
        lsp_block = _lsp_pregate(croot, goal, applied, trace)
        if lsp_block:
            # batch 10 item 4: the edit adds error diagnostics; rejected before a gate run is spent
            tree.restore()
            feedback = "the edit adds errors: " + "; ".join(lsp_block) + ". Fix the function without them"
            last = {**base, "ok": False, "honest": False, "note": "lsp blocked: " + "; ".join(lsp_block)[:160]}
            continue
        originals = dict(applied["originals"]) if isinstance(applied.get("originals"), dict) else {goal["file"]: applied.get("original") or ""}
        if cross_edits and cross_sec is not None:
            from core.agent import cross_file_type as _cft

            if not _cft.secondary_mypy_clean(croot, cross_sec, cross_sil):
                for _rel, _orig in originals.items():
                    revert(croot, _rel, _orig)
                tree.restore()
                feedback = f"secondary edit in {cross_sec['file']}:{cross_sec['symbol']} failed mypy or added silencers; fix cleanly"
                last = {**base, "ok": False, "honest": False, "note": "cross-file secondary mypy failed"}
                continue
        struct_block = _keep_struct(root, goal, originals, trace, croot=croot)
        if struct_block:
            # batch 12c fix 2: a deletion / stub / dropped state write is rejected before a gate run
            try:
                _a_txt = (croot / goal["file"]).read_text(encoding="utf-8", errors="ignore")
                _cd = sampling.compact_diff(applied.get("original") or "", _a_txt)
                trace["failed_diff"] = _cd
                session_fails.append({"diff": _cd, "why": "rejected struct: " + struct_block[:60]})
            except Exception:
                pass
            tree.restore()
            feedback = "the edit " + struct_block[:200] + ". Fix the function; do not delete or stub code"
            last = {**base, "ok": False, "honest": False, "note": "structure blocked: " + struct_block[:160]}
            continue
        if goal.get("kind") == "lint" and not pregate_retried:
            try:  # batch 25: fast single-file mypy/ruff check before spending 11-30 s on pytest gate
                from core.agent import agentic_ctx as _ac

                if _ac.pregate_repair_on():
                    diag = _ac.fast_target_diag(croot, goal)
                    if diag:
                        revert(croot, goal["file"], applied["original"])
                        tree.restore()
                        pregate_retried = True
                        tries = _one_more_try(i, tries)
                        trace["pregate_repair"] = True
                        feedback = diag + "\nFix the exact diagnostic above without adding type: ignore, cast(), or Any."
                        last = {**base, "ok": False, "honest": False, "note": "pregate repair: " + diag.splitlines()[0][:60]}
                        continue
            except Exception:
                pass
        t_gate = time.monotonic()
        if lazy is not None:
            verdict = gs.gate(croot, goal, {}, suite, aborts=n_aborts, trace=trace, lazy=lazy)
        else:
            verdict = gs.gate(croot, goal, baseline, suite, base_tamper=before.get("tamper"), aborts=n_aborts,
                              trace=trace)
        trace["t_gate_s"] = round(float(trace.get("t_gate_s") or 0.0) + time.monotonic() - t_gate, 2)
        trace["target_pass"] = bool(trace.get("target_pass")) or bool(verdict.get("target_ok") or verdict.get("ok"))
        if verdict.get("baseline_abort") or verdict.get("already_present"):
            # batch 17: found by the lazy baseline (after the target stage passed); same outcome as the eager path
            revert(croot, goal["file"], applied["original"])
            tree.restore()
            if verdict.get("already_present"):
                gs.mark(root, goal["id"], kept=True)
                return {**base, "ok": True, "honest": True, "note": "already present", "resolved": "already_passing"}
            aborted = str(verdict["baseline_abort"])
            before = lazy.res if lazy is not None and lazy.res is not None else {}
            if aborted == gs.DEADLINE_ABORT:
                return {**base, "ok": False, "honest": True, "note": "gate aborted: " + aborted, "gate_abort": aborted}
            row = gs.mark_abort(root, goal["id"], aborted, before)
            return {**base, "ok": False, "honest": True, "note": "gate aborted: " + aborted, "gate_abort": aborted,
                    "abort_n": row["n"], "timeout_s": before.get("timeout_s"), "suite_n_files": len(suite)}
        touched = tree.violations(allowed_files)
        if touched:
            # batch 9 (W1): a diff outside the goal file (tests/ always) is never kept, whatever the tests say
            verdict = {**verdict, "ok": False, "outside": touched}
        verdict = _keep_check(root, goal, originals, verdict, trace, croot=croot)
        if verdict["ok"]:
            trace["promote"] = _promote(root, croot, allowed_files, goal)
            _keep_record(root, goal, originals, pick, trace)
            try:
                from core.agent import exemplars

                if exemplars.recording():
                    after = (croot / goal["file"]).read_text(encoding="utf-8", errors="ignore")
                    exemplars.record_kept(root, goal, applied["original"], after, verdict)
                    if trace.get("exemplar"):
                        exemplars.note_use(root, str(trace["exemplar"]))
            except Exception as exc:
                trace["exemplar_error"] = type(exc).__name__
            gs.mark(root, goal["id"], kept=True)
            for sib in [g for g in gs.load_index(root)["goals"].values()
                        if g.get("nodeid") in set(gs.siblings(root, goal))]:
                gs.mark(root, sib["id"], kept=True)  # resolved by the same edit
            remember(root, goal["id"], "tests passed, 0 regressions" + (" via tool" if trace.get("tools") else ""),
                     kept=True, file=goal["file"])
            return {**base, "ok": True, "honest": True, "tests_ok": True, "regressions": 0,
                    "tx": ["read", "edit", "test", "guard", "promote"], "attempt": i + 1,
                    "suite_n": verdict["suite_n"], "checked": True}
        _fail_after = ""
        try:
            _fail_after = (croot / goal["file"]).read_text(encoding="utf-8", errors="ignore")
        except Exception:
            pass
        for _rel, _orig in originals.items():
            revert(croot, _rel, _orig)
        restored = tree.restore()  # batch 9/26: ALL touched paths
        feedback = gate_stages.regression_feedback(verdict) if verdict["n_regressions"] else verdict["tail"]
        note = "regression" if verdict["n_regressions"] else (
            "siblings failed" if verdict.get("target_pass") and verdict.get("siblings_failing") else "tests failed")
        if _fail_after:
            _cd = sampling.compact_diff(applied.get("original") or "", _fail_after)
            trace["failed_diff"] = _cd
            session_fails.append({"diff": _cd, "why": note + (": " + str(feedback).splitlines()[-1][:50] if feedback else "")})
        if verdict.get("outside"):
            note = "rejected: touched " + ", ".join(verdict["outside"][:3])
            feedback = "edit only the target function in " + goal["file"]
        elif verdict.get("abort"):
            note = "gate aborted: " + str(verdict["abort"])
        elif verdict.get("keep_guard"):
            note = "keep guard: " + str(verdict["keep_guard"])[:160]
        last = {**base, "ok": False, "honest": False, "note": note,
                "regressions": verdict["n_regressions"], "siblings_failing": len(verdict.get("siblings_failing") or [])}
        if verdict.get("regressions_unknown"):
            last["regressions_unknown"] = True  # batch 16: the target stage rejected before the full run
        if verdict.get("stage"):
            last["gate_stage"] = verdict["stage"]
        if restored:
            last["restored"] = restored
        if verdict.get("outside"):
            last["outside"] = verdict["outside"][:10]
        if (verdict["n_regressions"] and not regression_retried and i + 1 >= tries and gate_stages.retry_on()
                and not verdict.get("abort") and not verdict.get("outside") and not verdict.get("keep_guard")):
            # batch 16: one bounded extra try that is told which tests the edit broke (one model call at a time)
            regression_retried = True
            tries += 1
            trace["regression_retry"] = True
    note_final = str(last.get("note") or "tests failed")
    stuck_cooled = False
    if sampling.dedup_retry_on() and sampling.is_stuck_note(note_final):
        try:  # batch 24: early-cool goals stuck in repeated duplicate_reply / no_change loops
            from core.agent.outcome import trajectories

            if sampling.stuck_count(trajectories(root), goal["id"], current_note=note_final) >= sampling.stuck_n():
                gs.mark_exhausted(root, goal["id"])
                stuck_cooled = True
                trace["stuck_cooled"] = True
        except Exception:
            pass
    if not stuck_cooled:
        gs.mark(root, goal["id"], kept=False)
    remember(root, goal["id"], note_final, kept=False)
    return last


def _attempt_multi(root: Path, ask: Callable[..., str], goal: Dict[str, Any], pick: Any,
                   seen: Dict[str, str], places: List[Dict[str, Any]], croot: Optional[Path] = None) -> Dict[str, Any]:
    """Batch 5 (ETHER_MULTI_EDIT=1): 2-3 places in one FileTx; target + siblings + regression gate."""
    from core.agent import goal_source as gs
    from core.agent import multi_edit
    from core.agent.goal_quality import check

    trace: Dict[str, Any] = pick.trace if pick is not None else {}
    base = {"goal": goal["id"], "kind": goal["kind"], "file": goal["file"], "multi": len(places)}
    n_aborts = gs.aborts_of(root, goal["id"])
    croot = Path(croot) if croot is not None else Path(root)
    suite = gs.trim_suite(croot, goal, multi_edit.guard_suite(croot, goal, places), n_aborts)
    from core.agent import gate_stages

    before = gate_stages.baseline(root, croot, suite, aborts=n_aborts, trace=trace)  # batch 16: cached per tree
    baseline = before["status"]
    aborted = gs.baseline_abort(before)
    if aborted:
        if aborted == gs.DEADLINE_ABORT:  # batch 12: the pass ran out of time; the goal is not to blame
            return {**base, "ok": False, "honest": True, "note": "gate aborted: " + aborted, "gate_abort": aborted}
        row = gs.mark_abort(root, goal["id"], aborted, before)
        return {**base, "ok": False, "honest": True, "note": "gate aborted: " + aborted, "gate_abort": aborted,
                "abort_n": row["n"], "timeout_s": before.get("timeout_s"), "suite_n_files": len(suite)}
    if baseline.get(goal["nodeid"]) == "pass":
        gs.mark(root, goal["id"], kept=True)
        return {**base, "ok": True, "honest": True, "note": "already present", "resolved": "already_passing"}
    try:
        from core.agent.bandit import factored_behaviour, tries_for
        from core.learning import arm_behaviour

        behaviour = (factored_behaviour(pick.arm) or arm_behaviour(pick.arm)) if pick is not None else None
        tries = tries_for(pick.arm) if pick is not None else 1
    except Exception:
        behaviour, tries = None, 1
    feedback = ""
    last: Dict[str, Any] = {**base, "ok": False, "honest": False, "note": "no edit"}
    trace["spoiler"] = False
    trace["multi"] = len(places)
    from core.agent.tree_guard import TreeGuard

    tree = TreeGuard(croot).begin()  # batch 9
    for i in range(tries):
        prompt, kept_places = multi_edit.build_prompt(root, goal, places, behaviour, feedback=feedback)
        if not prompt:
            gs.mark(root, goal["id"], kept=False)
            return {**base, "ok": False, "honest": True, "note": "rejected: places do not fit the context"}
        current = "\n".join((croot / t["file"]).read_text(encoding="utf-8", errors="ignore")
                            for t in kept_places if (croot / t["file"]).is_file())
        q = check(goal, prompt, current)
        trace["spoiler"] = trace["spoiler"] or "spoiler" in q["reasons"]
        trace["prompt_chars"] = len(prompt)
        if not q["ok"]:
            gs.mark(root, goal["id"], kept=False)
            return {**base, "ok": False, "honest": True, "note": "rejected: " + ",".join(q["reasons"])}
        try:
            from core.agent.react import react

            n_reply = min(gs.reply_max(), max(gs.REPLY_MIN, multi_edit.reply_tokens(root, kept_places)))
            trace["reply_cap"] = n_reply
            row = react(ask, root, prompt, turns=2, n=n_reply)
            text = row.get("text") or ""
            trace["tools"] = ["search"] if row.get("used") else []
        except Exception as exc:
            if seen:
                return _infra(goal, seen)
            return {**base, "ok": False, "honest": False, "error": str(exc)[:200]}
        if seen and not text.strip():
            return _infra(goal, seen)
        trace["reply"] = text[-200:]
        edits, why = multi_edit.extract(text, kept_places)
        if not edits:
            feedback = why
            last = {**base, "ok": False, "honest": False, "note": "no edit: " + why}
            continue
        applied = multi_edit.apply(croot, edits)
        if not applied.get("ok"):
            feedback = str(applied.get("reason"))
            last = {**base, "ok": False, "honest": False, "note": "no edit: " + feedback}
            continue
        tx = applied["tx"]
        originals = {rel: (tx.saved.get(rel) or b"").decode("utf-8", errors="ignore")
                     for rel in applied["files"] if tx.saved.get(rel) is not None}
        try:  # batch 30: inject missing standard typing imports on multi-file edits too
            from core.agent import typing_imports as _ti

            if _ti.enabled():
                _ti_added = _ti.apply_to_files(croot, list(applied.get("files") or []))
                if _ti_added:
                    trace["typing_imports_added"] = _ti_added
        except Exception:
            pass
        struct_block = _keep_struct(root, goal, originals, trace, croot=croot)
        if struct_block:
            tx.revert()
            tree.restore()
            feedback = "the edit " + struct_block[:200] + ". Fix the code; do not delete or stub it"
            last = {**base, "ok": False, "honest": False, "note": "structure blocked: " + struct_block[:160],
                    "reverted": sorted(applied["files"])}
            continue
        verdict = gs.gate(croot, goal, baseline, suite, base_tamper=before.get("tamper"), aborts=n_aborts, trace=trace)
        touched = tree.violations(applied["files"])
        if touched:
            verdict = {**verdict, "ok": False, "outside": touched}
        if originals:
            verdict = _keep_check(root, goal, originals, verdict, trace, croot=croot)
        if verdict["ok"]:
            tx.commit()
            trace["promote"] = _promote(root, croot, applied["files"], goal)
            if originals:
                _keep_record(root, goal, originals, pick, trace)
            gs.mark(root, goal["id"], kept=True)
            for sib in [g for g in gs.load_index(root)["goals"].values()
                        if g.get("nodeid") in set(gs.siblings(root, goal))]:
                gs.mark(root, sib["id"], kept=True)
            for rel in applied["files"]:
                remember(root, goal["id"], f"tests passed, 0 regressions, {len(applied['files'])} files",
                         kept=True, file=rel)
            return {**base, "ok": True, "honest": True, "tests_ok": True, "regressions": 0,
                    "tx": ["read", "edit", "test", "guard", "promote"], "attempt": i + 1,
                    "files": applied["files"], "suite_n": verdict["suite_n"], "checked": True}
        tx.revert()
        restored = tree.restore()
        feedback = gate_stages.regression_feedback(verdict) if verdict["n_regressions"] else verdict["tail"]
        note = "regression" if verdict["n_regressions"] else (
            "siblings failed" if verdict.get("target_pass") and verdict.get("siblings_failing") else "tests failed")
        if verdict.get("outside"):
            note = "rejected: touched " + ", ".join(verdict["outside"][:3])
        elif verdict.get("abort"):
            note = "gate aborted: " + str(verdict["abort"])
        elif verdict.get("keep_guard"):
            note = "keep guard: " + str(verdict["keep_guard"])[:160]
        last = {**base, "ok": False, "honest": False, "note": note, "regressions": verdict["n_regressions"],
                "reverted": sorted(set(applied["files"]) | set(restored))}
        if verdict.get("regressions_unknown"):
            last["regressions_unknown"] = True
        if verdict.get("stage"):
            last["gate_stage"] = verdict["stage"]
    gs.mark(root, goal["id"], kept=False)
    remember(root, goal["id"], str(last.get("note") or "tests failed"), kept=False)
    return last


def _attempt(root: Path, ask: Callable[..., str], pick: Any = None, skip: Any = (),
             goal: Any = None) -> Dict[str, Any]:
    trace: Dict[str, Any] = pick.trace if pick is not None else {}
    seen: Dict[str, str] = {}
    ask = _guard(ask, seen)
    if goal is None:
        goal = next_goal(root, skip=skip)
    if goal is None:
        return {"ok": False, "honest": True, "note": "queue empty"}
    if goal.get("kind") in ("fix_test", "lint"):
        return _attempt_real(root, ask, goal, pick, seen)
    if goal.get("kind") == "grow_test":  # batch 21: a new test with its own honest gate (core/agent/test_growth)
        from core.agent import test_growth

        return test_growth.attempt(root, ask, goal, pick)
    if goal.get("kind") == "refactor":
        from core.agent import refactor

        return refactor.attempt(root, goal, pick)
    path = Path(root) / goal["file"]
    original = path.read_text(encoding="utf-8") if path.is_file() else ""
    from core.agent.skills import route

    found = route(root, "search", query=goal["symbol"])
    hits = found.get("hits") or []
    if goal["file"] in hits:
        remember(root, goal["id"], "already present", kept=True, file=goal["file"])
        return {"ok": True, "honest": True, "goal": goal["id"], "file": goal["file"], "note": "found by search"}
    if f"def {goal['symbol']}" in original and goal["id"] != "packed_count":
        remember(root, goal["id"], "already present", kept=True, file=goal["file"])
        return {"ok": True, "honest": True, "goal": goal["id"], "file": goal["file"], "note": "already present"}
    skeletons = {
        "packed_count": "def packed_count(text: str) -> int:\n    return text.count('### ')",
        "file_count": "def file_count(text: str) -> int:\n    return text.count('### ')",
        "is_over": "def is_over(text: str) -> bool:\n    from core.kernel.context_budget import context_char_budget\n    return len(text or '') > context_char_budget()",
        "budget_of": "def budget_of(model_ctx: int) -> int:\n    tokens = min(int(model_ctx * 0.35), 1800)\n    return max(800, tokens * 4)",
    }
    from core.agent.learn import skeleton as learned_skeleton

    body = skeletons.get(goal["id"]) or learned_skeleton(goal)
    if goal["symbol"] == "describe" and not body:
        name = Path(goal["file"]).stem
        body = f"def describe() -> str:\n    return '{name}'"
    lesson = recall(root)
    find = goal.get("find")
    if find:
        from core.agent.learn import skeleton as learned_skeleton

        body = learned_skeleton(goal) or body
        prompt = (
            f"Last: {lesson}\n"
            f"Find the file that defines {find}. "
            f"Reply with {{\"tool\":\"search\",\"args\":{{\"query\":\"{find}\"}}}}\n"
            f"Then write only:\n{body}\n"
        )
    elif body:
        prompt = f"Last: {lesson}\nWrite only this function. Do not explain.\n{body}\n"
    else:
        prompt = (
            f"Last: {lesson}\n"
            f"Add def {goal['symbol']}. The test is:\n{goal['test']}\n"
            "Reply with the whole function only.\n"
        )
    if pick is not None and getattr(pick, "addon", ""):
        prompt = prompt + pick.addon.strip() + "\n"
    trace["spoiler"] = bool(body)
    try:
        from core.agent.react import react

        row = react(ask, root, prompt, turns=3)
        text = row.get("text") or ""
        used_tool = bool(row.get("used"))
    except Exception as exc:
        if seen:
            return _infra(goal, seen)
        return {"ok": False, "honest": False, "goal": goal["id"], "error": str(exc)[:200]}
    if seen and not text.strip():
        return _infra(goal, seen)
    from core.agent.skills import call

    tool = call(root, text)
    if tool is not None and tool.get("skill") == "search" and tool.get("hits"):
        used_tool = True
        hits = [str(item).replace("\\", "/") for item in tool["hits"]]
        # The goal's test imports from goal["file"]; editing another file can
        # never pass. Keep the target and record what the search found.
        hit = goal["file"] if goal["file"] in hits else hits[0]
        try:
            text = ask(
                f"Found {hit}. Write only this:\n{body or ('def ' + goal['symbol'])}\n", n=240)
        except Exception:
            if seen:
                return _infra(goal, seen)
            raise
    if text.strip().startswith("READ") or text.strip().startswith("{"):
        try:
            text = ask("Copy this and nothing else:\n" + prompt, n=240)
        except Exception:
            pass
    start = text.find("def ")
    fn = text[start:].strip() if start >= 0 else ""
    trace["tools"] = ["search"] if used_tool else []
    trace["reply"] = text[-200:]
    if not fn.startswith(f"def {goal['symbol']}"):
        if body:
            try:
                text = ask("Copy this and nothing else:\n" + body, n=240)
            except Exception:
                pass
            start = text.find("def ")
            fn = text[start:].strip() if start >= 0 else ""
    if not fn.startswith(f"def {goal['symbol']}"):
        if seen:
            return _infra(goal, seen)
        remember(root, goal["id"], "no edit", kept=False)
        return {"ok": False, "honest": False, "goal": goal["id"], "note": "no function", "reply": text[-200:]}
    new = original.rstrip() + "\n\n" + fn + "\n"
    result = edit(root, goal["file"], original, new)
    if not result.get("ok"):
        remember(root, goal["id"], "no edit", kept=False)
        return {"ok": False, "honest": False, "goal": goal["id"], "note": result.get("reason")}
    checked = test(root, goal["test"])
    if not checked["ok"]:
        revert(root, goal["file"], original)
        remember(root, goal["id"], "tests failed", kept=False)
        return {"ok": False, "honest": False, "goal": goal["id"], "note": "tests failed"}
    remember(root, goal["id"], "tests passed" + (" via tool" if used_tool else ""), kept=True, file=goal["file"])
    from core.agent.checker import check

    verified = check(root, goal["id"])
    return {
        "ok": True,
        "honest": True,
        "goal": goal["id"],
        "file": goal["file"],
        "tx": ["search", "edit", "test", "check", "promote"],
        "tests_ok": True,
        "checked": verified.get("ok"),
    }


def run(root: Path, ask: Callable[..., str]) -> Dict[str, Any]:
    """Adaptive batch. Real goals: at most ETHER_REAL_PER_TICK attempts, a miss moves on.
    Legacy goals keep the old rule (stop on the first miss)."""
    from core.agent.learn import batch_size

    root = Path(root)
    from core.agent import pass_budget

    # batch 12: a scan shard (up to 240 s) only when the pass can still afford it and an attempt after it
    scan_ok = pass_budget.remaining() >= 240 + pass_budget.reserve_s() + pass_budget.est_attempt_s(root) \
        if pass_budget.T0 is not None else True
    scanned = _maybe_scan(root) if scan_ok else {"ran": False, "why": "pass budget"}
    pruned = None
    try:
        from core.agent import goal_source as _gs

        if _gs.enabled() and scan_ok:
            pruned = _gs.prune_resolved(root)  # batch 18: drop goals whose target passes, no model call
    except Exception as exc:
        pruned = {"ran": False, "error": type(exc).__name__}
    supplied = None
    try:
        from core.agent import goal_supply

        if goal_supply.enabled():
            supplied = goal_supply.generate(root)  # batch 19: real variant / lint goals, rate-capped, deduped
    except Exception as exc:
        supplied = {"ran": False, "error": type(exc).__name__}
    audited = None
    try:
        from core.agent import keep_guard

        if keep_guard.audit_on():
            audited = keep_guard.audit(root)  # batch 12c fix 3: last K keeps, inside the pass budget
    except Exception as exc:
        audited = {"ran": False, "error": type(exc).__name__}
    reaudited = None
    lab_step = None
    try:  # batch 31: re-check retained keeps with the refactor guard; then advance the strategy lab
        from core.agent import repair_ledger, strategy_lab

        if repair_ledger.enabled():
            reaudited = repair_ledger.reaudit(root)
        if strategy_lab.enabled():
            lab_step = strategy_lab.evaluate(root)
    except Exception as exc:
        lab_step = {"ran": False, "error": type(exc).__name__}
    scouted = None
    try:
        from core.agent import scouts

        if scouts.enabled():
            scouted = scouts.refill(root)  # batch 10 item 5e: CPU-only refill when selectable is low
    except Exception as exc:
        scouted = {"ran": False, "error": type(exc).__name__}
    size = batch_size(root)
    real_cap = int(os.getenv("ETHER_REAL_PER_TICK", "2"))
    kept: List[str] = []
    tried: List[str] = []
    real = 0
    infra_rotations = 0
    last: Dict[str, Any] = {"ok": False, "honest": True, "note": "none"}
    budget_log: List[Dict[str, Any]] = []
    for _ in range(size):
        ok_start, why = pass_budget.can_start(root)  # batch 12: never start an attempt the 1800 s kill would cut
        if not ok_start:
            budget_log.append(why)
            if not tried:
                last = {"ok": False, "honest": True, "note": "pass budget: no attempt started", "budget": why}
            break
        row = _one(root, ask, skip=tried)
        if row.get("note") == "queue empty" and tried:
            break  # keep the last real attempt as the tick's result
        last = row
        gid = str(last.get("goal") or "")
        if gid:
            tried.append(gid)
        if last.get("kind") in ("fix_test", "lint", "refactor", "grow_test") and last.get("note") != "already present":
            real += 1
        if last.get("ok"):
            if last.get("note") != "already present":
                kept.append(gid)
            if real >= real_cap:
                break
            continue
        if last.get("infra"):
            if (last.get("infra_backoff") or {}).get("cooled") and infra_rotations < 1:
                infra_rotations += 1
                continue  # batch 27: poison goal cooled -> rotate once to next healthy goal
            break
        if last.get("note") == "queue empty" or not last.get("kind") or real >= real_cap:
            break
    if budget_log:
        last["budget_stop"] = budget_log[-1]
    last["batch"] = kept
    last["tried"] = tried
    last["kept_n"] = len(kept)
    last["batch_size"] = size
    if scanned:
        last["scan"] = scanned
    if pruned and pruned.get("ran"):
        last["prune"] = pruned
    if supplied and supplied.get("ran"):
        last["supply"] = supplied
    if scouted:
        last["scouts"] = scouted
    if reaudited and reaudited.get("ran"):
        last["repair_reaudit"] = reaudited
    if lab_step and (lab_step.get("ran") or lab_step.get("error")):
        last["strategy_lab"] = lab_step
    if audited and audited.get("ran"):
        last["keep_audit"] = {k: audited.get(k) for k in ("audited", "reverted", "why")}
    state = load(root)
    state["kept_n"] = len(kept)
    try:  # batch 12: report legacy describe_* keeps apart from real ones (they are never selected again)
        from core.agent.goal_quality import filler_id

        ids = [str(g) for g in (state.get("goals") or [])]
        state["filler_retired"] = sum(1 for g in ids if filler_id(g))
        state["goals_real"] = [g for g in ids if not filler_id(g)]
        state["score"] = score(ids)  # batch 14: capped composition (ETHER_SOTA_FILLER_SHARE)
        last["sota_score"] = state["score"]["score"]
    except Exception:
        pass
    save(root, state)
    return last


SCAN_EVERY_S = int(os.getenv("ETHER_GOAL_SCAN_S", "900"))


def _maybe_scan(root: Path) -> Dict[str, Any] | None:
    """Refresh one shard of the failing-test index when it is stale or the queue is dry."""
    from core.agent import goal_source as gs

    if not gs.enabled() or os.getenv("ETHER_GOAL_SCAN", "1") == "0":
        return None
    data = gs.load_index(root)
    stale = True
    try:
        ts = datetime.fromisoformat(str(data.get("scan_ts")))
        stale = (datetime.now(timezone.utc) - ts).total_seconds() > SCAN_EVERY_S
    except Exception:
        pass
    if not stale and gs.next_real(root) is not None:
        return None
    try:
        row = gs.scan(root, n_files=int(os.getenv("ETHER_GOAL_SCAN_FILES", "8")))
        data = gs.load_index(root)
        data["scan_ts"] = datetime.now(timezone.utc).isoformat()
        gs.save_index(root, data)
        return row
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}
