"""Arm selection for real goals (batch 4, 2026-11-20). The honest gate is the only reward.

Why: the batch-2 learner is ``core.learning.BanditPolicy`` (epsilon-greedy with a
shrinkage prior, reward 0.75 pass / -0.9 fail). On the 1650 a real goal costs
~40-70 s (two guard runs + one or two 4B calls), so the loop gets a few hundred
graded pulls a day at best. With that little data the choice of explorer matters.
``scripts/bandit_sim.py`` compares the options with fixed seeds (docs/BANDITS.md).

``ETHER_BANDIT`` picks the selector for real goal kinds (fix_test / lint):

- ``thompson`` (default): Beta-Bernoulli Thompson sampling on reward 1 = honest
  pass with 0 regressions, 0 = anything else the model produced. Russo et al.,
  https://arxiv.org/abs/1707.02038 ; Chapelle & Li 2011.
- ``ucb``: UCB1 on the same 0/1 reward (Auer et al. 2002).
- ``egreedy``: the batch-2 path, byte-for-byte (BanditPolicy.select).
- ``linucb``: disjoint LinUCB over 7 goal features (Li et al. 2010). Data-hungry;
  kept for comparison, not recommended at 1650 pull rates.

Batch 12 (regression-aware): a refused edit that also broke other tests is worse than a plain
miss. Each regressing pull adds ``ETHER_BANDIT_REG_PENALTY`` (host 1.0, code 0) extra failures to the arm's Beta
posterior, and an arm whose regressed tests outnumber its pulls (after ``ETHER_BANDIT_DEMOTE_MIN_N``
pulls, 20) is demoted: not offered in that bucket while any other arm is (``ETHER_BANDIT_DEMOTE=0`` = off).
Live counts are backfilled once from trajectories.jsonl (``reg_backfill``). The reward stays 0/1.

Batch 14 (per-route suspension, ``ETHER_BANDIT_ROUTE_SUSPEND``, code 0, host 1): the same arm behaves very
differently per goal route (live: no_context broke 2.68 tests per pull on sbfl and kept 0 of 288, but kept 6 of
131 on test_import). Each route (sbfl, frame, test_import, lint, ...) keeps its own per-arm counts. An arm is
suspended on a route once it has ``ETHER_BANDIT_ROUTE_MIN_N`` (20) pulls there, breaks more than
``ETHER_BANDIT_ROUTE_REG_RATE`` (1.0) tests per pull, and keeps no more often than the route's pooled rate
(so the route's best keeper is never suspended). A suspended arm gets one probe pull every
``ETHER_BANDIT_ROUTE_PROBE`` (30) pulls on that route. Measured by scripts/learning_replay.py (docs/BATCH14.md).

Options: ``ETHER_BANDIT_GAMMA`` (default 1.0 = stationary; 0.98 = discounted, for
drift), ``ETHER_BANDIT_COST=1`` (pick by sampled pass rate per GPU-second; Xia et al.
2015), ``ETHER_BANDIT_ARMS`` (comma list; default REAL_ARMS), ``ETHER_BANDIT_FACTORED=1``
(style x context x retry factors, each with its own posterior).

State: ``<root>/memory/learning/bandit4_<kind>.json`` via core.spine.state_io
(single writer), capped at MAX_BUCKETS buckets and the allowed arm set.
Nothing here can pass a goal: it only decides what the 4B sees.
"""
from __future__ import annotations

import math
import os
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ALGOS = ("thompson", "ucb", "egreedy", "linucb")
DEFAULT_ALGO = "thompson"
# multifile asks for "# file:" blocks and with_asserts for embedded asserts; a real-goal
# edit is one function (+ constants), so both only waste pulls. Override with ETHER_BANDIT_ARMS.
REAL_ARMS: Tuple[str, ...] = ("default", "minimal", "repair_heavy", "no_context", "repo_map_on")
FACTORS: Dict[str, Tuple[str, ...]] = {
    "style": ("plain", "minimal", "defensive"),
    "ctx": ("file", "none", "map"),
    "retry": ("1", "2"),
}
STYLE_ADDON = {
    "plain": "",
    "minimal": "Minimal code only. No comments. Shortest correct solution.",
    "defensive": "Be defensive; validate inputs; avoid edge-case crashes.",
}
MAX_BUCKETS = 24
PRIOR_SECS = 45.0
PRIOR_N = 2.0
PROMOTE_PROB = 0.9
MC_DRAWS = 256
FEATURES = ("bias", "assert", "via_sbfl", "via_frame", "lint", "retried", "tractability")


# ---------------------------------------------------------------- config

def algo(kind: str = "fix_test") -> str:
    """Selector for a goal kind. Legacy ladder and refactor (rule-based) stay on egreedy."""
    if kind not in ("fix_test", "lint"):
        return "egreedy"
    name = (os.getenv("ETHER_BANDIT") or DEFAULT_ALGO).strip().lower()
    return name if name in ALGOS else DEFAULT_ALGO


def gamma() -> float:
    try:
        g = float(os.getenv("ETHER_BANDIT_GAMMA", "1.0"))
    except ValueError:
        g = 1.0
    return min(1.0, max(0.5, g))


def cost_aware() -> bool:
    return os.getenv("ETHER_BANDIT_COST", "0") == "1"


def factored() -> bool:
    return os.getenv("ETHER_BANDIT_FACTORED", "0") == "1"


def reg_penalty() -> float:
    """Batch 12: extra Beta failures per pull that regressed other tests (0 = batch 11)."""
    try:
        v = float(os.getenv("ETHER_BANDIT_REG_PENALTY", "0"))
    except ValueError:
        v = 0.0
    return min(5.0, max(0.0, v))


def demote_on() -> bool:
    return os.getenv("ETHER_BANDIT_DEMOTE", "1") != "0"


def demote_min_n() -> int:
    try:
        return max(1, int(os.getenv("ETHER_BANDIT_DEMOTE_MIN_N", "20")))
    except ValueError:
        return 20


def demoted(cell: Dict[str, float]) -> bool:
    """Batch 12: the arm has broken more tests than it has been pulled (and has enough pulls)."""
    n = int(cell.get("n", 0))
    return demote_on() and n >= demote_min_n() and float(cell.get("reg", 0.0)) > n


def eligible_arms(stats: Dict[str, Dict[str, float]], arm_list: Sequence[str]) -> List[str]:
    """Arms the selector may pick: demoted arms drop out while at least one other arm remains."""
    arm_list = list(arm_list)
    keep = [a for a in arm_list if not demoted(stats.get(a) or {})]
    return keep or arm_list


def _env_num(name: str, default: float, lo: float) -> float:
    try:
        return max(lo, float(os.getenv(name, str(default))))
    except ValueError:
        return default


def route_suspend_on() -> bool:
    return os.getenv("ETHER_BANDIT_ROUTE_SUSPEND", "0") == "1"


def route_min_n() -> int:
    return int(_env_num("ETHER_BANDIT_ROUTE_MIN_N", 20, 1))


def route_reg_rate() -> float:
    return _env_num("ETHER_BANDIT_ROUTE_REG_RATE", 1.0, 0.0)


def route_probe_every() -> int:
    return int(_env_num("ETHER_BANDIT_ROUTE_PROBE", 30, 1))


def route_key(kind: str, goal: Optional[Dict[str, Any]] = None) -> str:
    """Same names as goal_source.route_of / learning_summary metrics.by_via."""
    if kind == "lint" or (goal or {}).get("kind") == "lint":
        return "lint"
    return str((goal or {}).get("via") or (goal or {}).get("kind") or kind or "other")


def route_suspended(cells: Dict[str, Dict[str, float]], arm_list: Sequence[str],
                    min_n: Optional[int] = None, rate: Optional[float] = None) -> List[str]:
    """Batch 14 (pure): arms of one route that break tests faster than `rate` per pull after `min_n` pulls
    and keep no better than the route's pooled pass rate."""
    min_n = route_min_n() if min_n is None else min_n
    rate = route_reg_rate() if rate is None else rate
    pool_n = sum(int((cells.get(a) or {}).get("n", 0)) for a in arm_list)
    pool_p = sum(int((cells.get(a) or {}).get("passes", 0)) for a in arm_list)
    out = []
    for a in arm_list:
        c = cells.get(a) or {}
        n = int(c.get("n", 0)) - int(c.get("n_unk", 0))  # batch 16: pulls whose regression count is unknown
        if n < min_n or float(c.get("reg", 0.0)) / n <= rate:
            continue
        if pool_n and int(c.get("passes", 0)) * pool_n > pool_p * n:
            continue  # keeps more often than the route as a whole: its regressions are the price of keeps
        out.append(a)
    return out


def route_update(route: Dict[str, Any], arm: str, reward01: int, regressions: Optional[int] = 0) -> None:
    """regressions=None (batch 16): a staged-gate target reject never ran the regression suite; the pull counts
    for keeps but stays out of the regression rate (n_unk), so fail-fast cannot make an arm look safer."""
    cells = route.setdefault("arms", {})
    c = cells.setdefault(arm, {"n": 0, "passes": 0, "reg": 0.0})
    c["n"] = int(c.get("n", 0)) + 1
    c["passes"] = int(c.get("passes", 0)) + (1 if reward01 else 0)
    if regressions is None and not reward01:
        c["n_unk"] = int(c.get("n_unk", 0)) + 1
    elif not reward01:
        c["reg"] = float(c.get("reg", 0.0)) + max(0, int(regressions or 0))
    route["since_probe"] = int(route.get("since_probe", 0)) + 1


def route_live(route: Dict[str, Any], arm_list: Sequence[str]) -> Tuple[List[str], List[str], bool]:
    """(arms the selector may pick, suspended arms, probe due). A probe offers every arm once per
    route_probe_every() pulls on the route, so a suspended arm can earn its way back."""
    arm_list = list(arm_list)
    sus = route_suspended(route.get("arms") or {}, arm_list)
    if not sus:
        return arm_list, [], False
    if int(route.get("since_probe", 0)) >= route_probe_every():
        return arm_list, sus, True
    live = [a for a in arm_list if a not in sus]
    return (live or arm_list), sus, False


def arms() -> List[str]:
    from core.learning import STRATEGY_BEHAVIOUR

    raw = os.getenv("ETHER_BANDIT_ARMS", "")
    names = [a.strip() for a in raw.split(",") if a.strip()] if raw else list(REAL_ARMS)
    names = [a for a in names if a in STRATEGY_BEHAVIOUR]
    names = names or list(REAL_ARMS)
    try:
        from core.agent import exemplars

        if exemplars.arm_on() and exemplars.ARM not in names:
            names.append(exemplars.ARM)  # batch 7: ETHER_EXEMPLARS=1
    except Exception:
        pass
    return names


# ---------------------------------------------------------------- pure algorithms (shared with the simulator)

def _cell(stats: Dict[str, Dict[str, float]], arm: str) -> Dict[str, float]:
    return stats.setdefault(arm, {"s": 0.0, "f": 0.0, "n": 0, "secs": 0.0, "passes": 0})


def mean(cell: Dict[str, float]) -> float:
    return (1.0 + cell.get("s", 0.0)) / (2.0 + cell.get("s", 0.0) + cell.get("f", 0.0))


def mean_secs(stats: Dict[str, Dict[str, float]], arm: str) -> float:
    cell = stats.get(arm) or {}
    return (float(cell.get("secs", 0.0)) + PRIOR_SECS) / (int(cell.get("n", 0)) + 1)


def prior(stats: Dict[str, Dict[str, float]], kind: str = "pooled") -> Tuple[float, float]:
    """Beta prior. "pooled" (default): PRIOR_N pseudo-pulls at the bucket's pooled pass rate
    (empirical Bayes). Beta(1,1) is optimistic when true rates are ~0.1 and over-explores a
    5-arm, few-hundred-pull problem (bandit_sim: see docs/BANDITS.md)."""
    if kind == "uniform":
        return 1.0, 1.0
    s_tot = sum(float(c.get("s", 0.0)) for c in stats.values())
    f_tot = sum(float(c.get("f", 0.0)) for c in stats.values())
    m = (s_tot + 1.0) / (s_tot + f_tot + 2.0)
    return PRIOR_N * m, PRIOR_N * (1.0 - m)


def thompson_draws(stats: Dict[str, Dict[str, float]], arm_list: Sequence[str], rng: random.Random,
                   cost: bool = False, prior_kind: str = "pooled") -> Dict[str, float]:
    out = {}
    a0, b0 = prior(stats, prior_kind)
    for a in arm_list:
        c = stats.get(a) or {}
        theta = rng.betavariate(a0 + float(c.get("s", 0.0)), b0 + float(c.get("f", 0.0)))
        out[a] = theta / mean_secs(stats, a) if cost else theta
    return out


def ucb_scores(stats: Dict[str, Dict[str, float]], arm_list: Sequence[str], cost: bool = False) -> Dict[str, float]:
    """UCB1 on discounted counts (D-UCB when gamma < 1). Untried arms score +inf."""
    total = sum(float((stats.get(a) or {}).get("s", 0.0)) + float((stats.get(a) or {}).get("f", 0.0))
                for a in arm_list)
    out = {}
    for a in arm_list:
        c = stats.get(a) or {}
        n = float(c.get("s", 0.0)) + float(c.get("f", 0.0))
        if n <= 1e-9:
            out[a] = float("inf")
            continue
        val = float(c.get("s", 0.0)) / n + math.sqrt(2.0 * math.log(max(total, 1.0 + 1e-9)) / n)
        out[a] = val / mean_secs(stats, a) if cost else val
    return out


def select(name: str, stats: Dict[str, Dict[str, float]], arm_list: Sequence[str], rng: random.Random,
           cost: bool = False, prior_kind: str = "pooled") -> Tuple[str, str]:
    """(arm, reason) for thompson / ucb. Ties break by rng."""
    arm_list = list(arm_list)
    if name == "ucb":
        scores = ucb_scores(stats, arm_list, cost)
        reason = "cover" if any(math.isinf(v) for v in scores.values()) else "ucb"
    else:
        scores = thompson_draws(stats, arm_list, rng, cost, prior_kind)
        reason = "sample"
    best = max(scores.values())
    top = [a for a in arm_list if scores[a] >= best - 1e-12]
    return rng.choice(top), reason


def propensity(name: str, stats: Dict[str, Dict[str, float]], arm_list: Sequence[str], arm: str,
               seed: int = 0, draws: int = MC_DRAWS, cost: bool = False, prior_kind: str = "pooled") -> float:
    """P(select == arm). Exact for ucb ties, Monte Carlo for thompson. Logged for replay."""
    arm_list = list(arm_list)
    if name == "ucb":
        scores = ucb_scores(stats, arm_list, cost)
        best = max(scores.values())
        top = [a for a in arm_list if scores[a] >= best - 1e-12]
        return 1.0 / len(top) if arm in top else 1e-6
    rng = random.Random(seed)
    hits = 0
    for _ in range(draws):
        d = thompson_draws(stats, arm_list, rng, cost, prior_kind)
        if max(d, key=lambda a: (d[a], -arm_list.index(a))) == arm:
            hits += 1
    return max(1e-6, hits / float(draws))


def update(stats: Dict[str, Dict[str, float]], arm: str, reward01: int, secs: float = 0.0,
           g: float = 1.0, regressions: int = 0, penalty: Optional[float] = None) -> None:
    """Discount every arm in the bucket by g (dTS / D-UCB), then add the outcome.
    Batch 12: a failed pull that regressed tests adds `penalty` extra failures (negative evidence)."""
    if g < 1.0:
        for c in stats.values():
            c["s"] = float(c.get("s", 0.0)) * g
            c["f"] = float(c.get("f", 0.0)) * g
    c = _cell(stats, arm)
    if reward01:
        c["s"] = float(c["s"]) + 1.0
        c["passes"] = int(c.get("passes", 0)) + 1
    else:
        c["f"] = float(c["f"]) + 1.0
    reg = max(0, int(regressions or 0))
    if reg and not reward01:
        c["f"] = float(c["f"]) + (reg_penalty() if penalty is None else float(penalty))
        c["reg"] = float(c.get("reg", 0.0)) + reg
        c["reg_pulls"] = int(c.get("reg_pulls", 0)) + 1
    c["n"] = int(c.get("n", 0)) + 1
    c["secs"] = float(c.get("secs", 0.0)) + max(0.0, float(secs or 0.0))


def prob_better(stats: Dict[str, Dict[str, float]], arm: str, incumbent: str, seed: int = 0,
                draws: int = 2000) -> float:
    """P(theta_arm > theta_incumbent) under the Beta posteriors."""
    rng = random.Random(seed)
    a, b = stats.get(arm) or {}, stats.get(incumbent) or {}
    wins = 0
    for _ in range(draws):
        if rng.betavariate(1 + a.get("s", 0.0), 1 + a.get("f", 0.0)) > rng.betavariate(1 + b.get("s", 0.0),
                                                                                       1 + b.get("f", 0.0)):
            wins += 1
    return wins / float(draws)


def entropy(stats: Dict[str, Dict[str, float]], arm_list: Sequence[str]) -> float:
    """Shannon entropy (bits) of the pull distribution; 0 = one arm only."""
    ns = [int((stats.get(a) or {}).get("n", 0)) for a in arm_list]
    tot = sum(ns)
    if not tot:
        return 0.0
    return round(-sum((n / tot) * math.log2(n / tot) for n in ns if n), 4)


# ---- LinUCB (disjoint), pure python Sherman-Morrison; d = len(FEATURES)

def lin_new(d: int) -> Dict[str, Any]:
    return {"A_inv": [[1.0 if i == j else 0.0 for j in range(d)] for i in range(d)], "b": [0.0] * d, "n": 0}


def _mv(m: List[List[float]], v: Sequence[float]) -> List[float]:
    return [sum(r[j] * v[j] for j in range(len(v))) for r in m]


def lin_score(model: Dict[str, Any], x: Sequence[float], alpha: float = 1.0) -> float:
    ainv, b = model["A_inv"], model["b"]
    theta = _mv(ainv, b)
    ax = _mv(ainv, x)
    return sum(t * xi for t, xi in zip(theta, x, strict=True)) + alpha * math.sqrt(max(0.0, sum(xi * a for xi, a in zip(x, ax, strict=True))))


def lin_update(model: Dict[str, Any], x: Sequence[float], r: float) -> None:
    ainv = model["A_inv"]
    ax = _mv(ainv, x)
    denom = 1.0 + sum(xi * a for xi, a in zip(x, ax, strict=True))
    d = len(x)
    model["A_inv"] = [[ainv[i][j] - ax[i] * ax[j] / denom for j in range(d)] for i in range(d)]
    model["b"] = [bi + r * xi for bi, xi in zip(model["b"], x, strict=True)]
    model["n"] = int(model.get("n", 0)) + 1


def features(goal: Optional[Dict[str, Any]], tries: int = 0) -> List[float]:
    g = goal or {}
    via = str(g.get("via") or "")
    return [1.0,
            1.0 if str(g.get("error_kind") or "") == "AssertionError" else 0.0,
            1.0 if via == "sbfl" else 0.0,
            1.0 if via in ("frame", "frame_assign", "import_error") else 0.0,
            1.0 if g.get("kind") == "lint" else 0.0,
            1.0 if tries > 0 else 0.0,
            float(g.get("tractability") or 0.5)]


# ---- factored arms: one name "f:<style>.<ctx>.<retry>", one posterior per factor level

def factored_select(stats: Dict[str, Dict[str, float]], rng: random.Random) -> str:
    parts = []
    for fac, levels in FACTORS.items():
        draws = {lv: rng.betavariate(1 + (stats.get(f"{fac}={lv}") or {}).get("s", 0.0),
                                     1 + (stats.get(f"{fac}={lv}") or {}).get("f", 0.0)) for lv in levels}
        parts.append(max(levels, key=lambda lv: draws[lv]))
    return "f:" + ".".join(parts)


def factored_levels(arm: str) -> List[str]:
    vals = arm[2:].split(".")
    return [f"{fac}={v}" for fac, v in zip(FACTORS, vals, strict=False)]


def factored_update(stats: Dict[str, Dict[str, float]], arm: str, reward01: int, secs: float = 0.0,
                    g: float = 1.0) -> None:
    if g < 1.0:
        for c in stats.values():
            c["s"] = float(c.get("s", 0.0)) * g
            c["f"] = float(c.get("f", 0.0)) * g
    for lv in factored_levels(arm):
        update(stats, lv, reward01, secs, g=1.0)


def factored_behaviour(arm: str):
    """ArmBehaviour for a factored arm name; None if the name is not factored."""
    if not str(arm).startswith("f:"):
        return None
    from core.learning import ArmBehaviour

    try:
        style, ctx, _retry = arm[2:].split(".")
    except ValueError:
        return None
    return ArmBehaviour(prompt_addon=STYLE_ADDON.get(style, ""), use_workspace_context=ctx != "none",
                        use_experience=ctx != "none", use_few_shot=ctx != "none", force_repo_map=ctx == "map")


def tries_for(arm: str) -> int:
    """Edit attempts per goal for an arm: repair_heavy and f:*.2 get the failure as feedback once."""
    arm = str(arm or "")
    if arm == "repair_heavy":
        return 2
    if arm.startswith("f:") and arm.endswith(".2"):
        return 2
    return 1


# ---------------------------------------------------------------- live state

def state_path(root: Path, kind: str) -> Path:
    return Path(root) / "memory" / "learning" / f"bandit4_{kind}.json"


def load(root: Path, kind: str) -> Dict[str, Any]:
    from core.spine.state_io import read_json

    data = read_json(state_path(root, kind), {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("schema", 1)
    data.setdefault("buckets", {})
    data.setdefault("lin", {})
    data.setdefault("fact", {})
    data.setdefault("routes", {})
    if not data.get("reg_backfill"):
        _backfill_regressions(root, kind, data)
    if not data.get("route_backfill"):
        _backfill_routes(root, kind, data)
    return data


def _backfill_routes(root: Path, kind: str, data: Dict[str, Any]) -> None:
    """Batch 14, once per state file: per-route arm counts from the graded trajectories already on disk."""
    try:
        from core.agent.outcome import trajectories

        rows = trajectories(root)
    except Exception:
        rows = []
    for r in rows:
        if r.get("reward01") is None or str(r.get("arm") or "").startswith("f:") or not r.get("arm"):
            continue
        rkind = str(r.get("bucket") or "").split(":", 1)[0] or str(r.get("goal_kind") or "")
        if rkind != kind:
            continue
        via = route_key(kind, {"via": r.get("via"), "kind": r.get("goal_kind")})
        route_update(data["routes"].setdefault(via, {}), str(r["arm"]), int(r.get("reward01") or 0),
                     None if r.get("regressions_unknown") else int(r.get("regressions") or 0))
        data["_route_bf_last"] = [via, str(r["arm"]), int(r.get("reward01") or 0)]
    for route in data["routes"].values():
        route["since_probe"] = 0
    data["route_backfill"] = 1


def _backfill_regressions(root: Path, kind: str, data: Dict[str, Any]) -> None:
    """Batch 12, once per state file: replay the regression counts of graded trajectories into the
    bucket cells (the batch 4-11 posteriors only saw 0/1). Pull and pass counts are left alone."""
    try:
        from core.agent.outcome import trajectories

        rows = trajectories(root)
    except Exception:
        rows = []
    pen = reg_penalty()
    prefix = kind + ":"
    for r in rows:
        if r.get("reward01") is None or int(r.get("reward01") or 0):
            continue
        reg = int(r.get("regressions") or 0)
        bucket = str(r.get("bucket") or "")
        if reg <= 0 or not bucket.startswith(prefix) or str(r.get("arm") or "").startswith("f:"):
            continue
        cells = data["buckets"].get(bucket[len(prefix):])
        if not isinstance(cells, dict) or r.get("arm") not in cells:
            continue
        c = cells[r["arm"]]
        c["reg"] = float(c.get("reg", 0.0)) + reg
        c["reg_pulls"] = int(c.get("reg_pulls", 0)) + 1
        c["f"] = float(c.get("f", 0.0)) + pen
    data["reg_backfill"] = 1


def save(root: Path, kind: str, data: Dict[str, Any]) -> None:
    from core.spine.state_io import write_json

    buckets = data.get("buckets") or {}
    if len(buckets) > MAX_BUCKETS:  # keep the most-pulled buckets
        keep = sorted(buckets, key=lambda b: -sum(int(c.get("n", 0)) for c in buckets[b].values()))[:MAX_BUCKETS]
        data["buckets"] = {b: buckets[b] for b in keep}
    allowed = set(arms())
    for b, cells in list((data.get("buckets") or {}).items()):
        data["buckets"][b] = {a: c for a, c in cells.items() if a in allowed or a.startswith("f:")}
    data["lin"] = {a: m for a, m in (data.get("lin") or {}).items() if a in allowed}
    routes = data.get("routes") or {}
    if len(routes) > MAX_BUCKETS:
        keep = sorted(routes, key=lambda v: -sum(int(c.get("n", 0)) for c in (routes[v].get("arms") or {}).values()))
        data["routes"] = {v: routes[v] for v in keep[:MAX_BUCKETS]}
    data.pop("_route_bf_last", None)
    data["updated"] = datetime.now(timezone.utc).isoformat()
    write_json(state_path(root, kind), data)


def choose(root: Path, kind: str, bucket: str, goal: Optional[Dict[str, Any]] = None,
           rng: Optional[random.Random] = None, tries: int = 0) -> Tuple[str, float, str, Dict[str, Any]]:
    """(arm, propensity, reason, trace) for a real goal under the configured selector."""
    name = algo(kind)
    rng = rng or random.Random()
    data = load(root, kind)
    arm_list = arms()
    trace: Dict[str, Any] = {"algo": name}
    if "exemplar" in arm_list:
        try:
            from core.agent import exemplars

            eligible = exemplars.available(root, goal)
        except Exception:
            eligible = False
        trace["exemplar_eligible"] = eligible  # A/B: compare arms only on attempts where both could run
        if not eligible:
            arm_list = [a for a in arm_list if a != "exemplar"]  # no candidate: do not waste the pull
    if factored():
        stats = data["fact"].setdefault(bucket, {})
        arm = factored_select(stats, rng)
        return arm, 1.0, "factored", {**trace, "algo": "factored"}
    if name == "linucb":
        x = features(goal, tries)
        scores = {a: lin_score(data["lin"].get(a) or lin_new(len(x)), x) for a in arm_list}
        best = max(scores.values())
        arm = rng.choice([a for a in arm_list if scores[a] >= best - 1e-12])
        return arm, 1.0, "linucb", {**trace, "x": [round(v, 3) for v in x]}
    stats = data["buckets"].setdefault(bucket, {})
    # batch 14: with per-route suspension on, the bucket-wide demotion is replaced (it would drop an arm on every
    # route because it breaks tests on one: live no_context kept 6 of 11 keeps on test_import)
    live = arm_list if route_suspend_on() else eligible_arms(stats, arm_list)
    if len(live) < len(arm_list):
        trace["demoted"] = [a for a in arm_list if a not in live]  # batch 12: regression-heavy arms
        arm_list = live
    if route_suspend_on():  # batch 14: per-route suspension of regression-heavy arms
        via = route_key(kind, goal)
        live, sus, probe = route_live((data.get("routes") or {}).get(via) or {}, arm_list)
        if sus:
            trace["route"] = via
            trace["route_suspended"] = sus
            trace["route_probe"] = probe
            arm_list = live
    try:  # batch 24: on retry at T=0.0, rotate away from arms that already failed on this goal
        from core.agent import sampling

        if sampling.dedup_retry_on() and tries > 0 and goal and goal.get("id"):
            from core.agent.outcome import trajectories

            tried = sampling.prior_arms(trajectories(root), str(goal["id"]))
            fresh = [a for a in arm_list if a not in tried]
            if fresh and len(fresh) < len(arm_list):
                arm_list = fresh
                trace["arm_rotated"] = True
                trace["tried_arms"] = tried
    except Exception:
        pass
    arm, reason = select(name, stats, arm_list, rng, cost_aware())
    seed = rng.randrange(1 << 30)
    prop = propensity(name, stats, arm_list, arm, seed=seed, cost=cost_aware())
    if cost_aware():
        trace["cost"] = True
    return arm, prop, reason, trace


def record(root: Path, kind: str, bucket: str, arm: str, reward01: int, secs: float = 0.0,
           goal: Optional[Dict[str, Any]] = None, tries: int = 0, regressions: Optional[int] = 0,
           route: Optional[str] = None) -> Dict[str, Any]:
    """Credit one honest-gate outcome. reward01 is 1 only for tests_ok with 0 regressions."""
    if kind not in ("fix_test", "lint"):
        return {"skipped": True}
    data = load(root, kind)
    if str(arm).startswith("f:"):
        factored_update(data["fact"].setdefault(bucket, {}), arm, reward01, secs, gamma())
    else:
        update(data["buckets"].setdefault(bucket, {}), arm, reward01, secs, gamma(), regressions=regressions)
        x = features(goal, tries)
        model = data["lin"].get(arm) or lin_new(len(x))
        lin_update(model, x, float(reward01))
        data["lin"][arm] = model
        via = route or route_key(kind, goal)
        # outcome.record appends the trajectory first: a backfill that ran just now already counted this pull
        counted = data.pop("_route_bf_last", None) == [via, str(arm), int(reward01)]
        if (route or goal) and not counted:  # the keep audit's late penalty has no route: it stays out
            route_row = data.setdefault("routes", {}).setdefault(via, {})
            if route_suspend_on() and route_live(route_row, arms())[2]:
                route_row["since_probe"] = -1  # the probe window was just used; route_update makes it 0
            route_update(route_row, arm, reward01, regressions)
    save(root, kind, data)
    return {"arm": arm, "reward01": int(reward01), "regressions": int(regressions or 0)}


def summary(root: Path, kinds: Iterable[str] = ("fix_test", "lint")) -> Dict[str, Any]:
    """Published view (learning_summary.json): per kind, per bucket, per arm. Numbers only."""
    out: Dict[str, Any] = {"algo": {k: algo(k) for k in kinds}, "gamma": gamma(), "cost_aware": cost_aware(),
                           "factored": factored(), "arms": arms(), "reg_penalty": reg_penalty(),
                           "demote": demote_on(), "route_suspend": route_suspend_on()}
    for kind in kinds:
        data = load(root, kind)
        rows = {}
        for bucket, stats in sorted((data.get("buckets") or {}).items())[:MAX_BUCKETS]:
            arm_list = [a for a in arms() if a in stats] or arms()
            rows[bucket] = {
                "entropy_bits": entropy(stats, arms()),
                "arms": {a: {"n": int(c.get("n", 0)), "passes": int(c.get("passes", 0)),
                             "post_mean": round(mean(c), 3),
                             "regressions": int(float(c.get("reg", 0.0))), "reg_pulls": int(c.get("reg_pulls", 0)),
                             "secs_per_pull": round(float(c.get("secs", 0.0)) / max(1, int(c.get("n", 0))), 1)}
                         for a, c in sorted(stats.items()) if a in arm_list},
            }
            if len(arm_list) > 1:
                live = arm_list if route_suspend_on() else eligible_arms(stats, arm_list)  # batch 12
                rows[bucket]["p_best"] = {a: (round(propensity("thompson", stats, live, a, seed=7, draws=400), 3)
                                              if a in live else 0.0) for a in arm_list}
                rows[bucket]["demoted"] = [a for a in arm_list if a not in live]
        out[kind] = rows
        routes = {}
        for via, route in sorted((data.get("routes") or {}).items())[:MAX_BUCKETS]:
            cells = route.get("arms") or {}
            arm_list = [a for a in arms() if a in cells]
            routes[via] = {"arms": {a: {"n": int(cells[a].get("n", 0)), "passes": int(cells[a].get("passes", 0)),
                                        "reg_per_pull": round(float(cells[a].get("reg", 0.0))
                                                              / max(1, int(cells[a].get("n", 0))), 3)}
                                    for a in arm_list},
                           "suspended": route_suspended(cells, arm_list)}
        out[kind + "_routes"] = routes
    return out
