"""Batch 27 tests: rich HTTPError + Ollama heal, poison-goal infra backoff,
memory-safe host_selfcheck, bandit-seeded route_ledger, and duplicate-reply temperature escape."""
from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path

from core.agent import goal_source, infra_backoff, ollama_heal, route_ledger, sampling, sota
from scripts import host_selfcheck


def _http_err(code: int, body: str, reason: str = "Internal Server Error") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="http://127.0.0.1:11434/api/chat",
        code=code,
        msg=reason,
        hdrs={},  # type: ignore[arg-type]
        fp=io.BytesIO(body.encode("utf-8")),
    )


def test_ollama_heal_formats_http_error_and_redacts_secrets():
    exc = _http_err(500, json.dumps({"error": "llama runner process has terminated: Bearer ghp_1234567890abcdef"}))
    summary = ollama_heal.format_infra_error(exc)
    assert "500" in summary
    assert "llama runner process has terminated" in summary
    assert "ghp_1234567890abcdef" not in summary
    assert "[REDACTED]" in summary


def test_ollama_heal_retries_reduced_ctx_and_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_OLLAMA_HEAL", "1")
    calls = []

    def flaky(prompt: str, ctx: int) -> str:
        calls.append((len(prompt), ctx))
        if len(calls) == 1:
            raise _http_err(500, json.dumps({"error": "model requires more system memory"}))
        return '{"message":{"content":"ok"}}'

    out = ollama_heal.call_with_heal(flaky, "x" * 6000, 4096, root=tmp_path)
    assert out == '{"message":{"content":"ok"}}'
    assert len(calls) == 2
    assert calls[1][1] == 2048
    assert calls[1][0] <= 4250

    # If reduced-ctx retry also fails with 500, restart_fn runs once and retries
    calls2 = []
    restarts = []

    def always_500_until_restart(prompt: str, ctx: int) -> str:
        calls2.append(ctx)
        if len(calls2) <= 2:
            raise _http_err(500, json.dumps({"error": "llama runner process has terminated"}))
        return "healed"

    def fake_restart(root: Path) -> dict:
        restarts.append(root)
        return {"ok": True}

    out2 = ollama_heal.call_with_heal(always_500_until_restart, "prompt", 4096, root=tmp_path, restart_fn=fake_restart)
    assert out2 == "healed"
    assert len(restarts) == 1 and len(calls2) == 3


def test_ollama_heal_off_by_default(monkeypatch):
    monkeypatch.delenv("ETHER_OLLAMA_HEAL", raising=False)
    calls = 0

    def fail(prompt: str, ctx: int) -> str:
        nonlocal calls
        calls += 1
        raise _http_err(500, '{"error":"oom"}')

    try:
        ollama_heal.call_with_heal(fail, "p", 4096)
        assert False, "expected HTTPError"
    except urllib.error.HTTPError:
        assert calls == 1


def test_sota_guard_logs_http_status_and_body():
    seen = {}

    def boom(prompt: str, n: int = 240) -> str:
        raise _http_err(500, json.dumps({"error": "cuda out of memory"}))

    guarded = sota._guard(boom, seen)
    try:
        guarded("hi")
    except urllib.error.HTTPError:
        pass
    res = sota._infra({"id": "g1"}, seen)
    assert res["infra"] is True
    assert res["http_status"] == 500
    assert "500" in res["note"] and "cuda out of memory" in res["note"]


def test_infra_backoff_cools_poison_goal_and_blocks_in_goal_source(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_INFRA_BACKOFF", "1")
    monkeypatch.setenv("ETHER_INFRA_BACKOFF_N", "2")
    monkeypatch.setenv("ETHER_INFRA_BACKOFF_S", "3600")
    now = 1_700_000_000.0
    e1 = infra_backoff.record_infra(tmp_path, "g_bad", "infra: HTTPError 500", now=now)
    assert e1["n"] == 1 and e1["cooled"] is False
    assert "g_bad" not in infra_backoff.cooling_goals(tmp_path, now=now)

    e2 = infra_backoff.record_infra(tmp_path, "g_bad", "infra: HTTPError 500", now=now + 10)
    assert e2["n"] == 2 and e2["cooled"] is True
    assert "g_bad" in infra_backoff.cooling_goals(tmp_path, now=now + 20)

    # Verify goal_source._blocked reports infra_cooling
    (tmp_path / "m.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    g = {"id": "g_bad", "file": "m.py", "symbol": "f", "via": "lint"}
    why = goal_source._blocked(tmp_path, g, {"tries": {}, "aborts": {}}, now + 20, thr=set())
    assert why == "infra_cooling"

    # Healthy attempt clears backoff
    infra_backoff.clear_goal(tmp_path, "g_bad")
    assert "g_bad" not in infra_backoff.cooling_goals(tmp_path, now=now + 20)


def test_selfcheck_ast_and_isolated_fallback(monkeypatch, tmp_path):
    # Real repo AST check passes cleanly with 0 broken
    res = host_selfcheck.check_imports_ast(Path("."))
    assert res["ok"] is True and res["n_broken"] == 0 and res["mode"] == "ast"
    assert res["checked"] >= 200

    # Broken import is caught by AST verifier
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "core" / "a.py").write_text("from core.b import missing_sym\n", encoding="utf-8")
    (tmp_path / "core" / "b.py").write_text("def present():\n    return 1\n", encoding="utf-8")
    bad = host_selfcheck.check_imports_ast(tmp_path, rels=("core/a.py",), pkgs=("core",))
    assert bad["ok"] is False and bad["n_broken"] == 1
    assert "missing_sym" in bad["broken"][0]

    # Isolated subprocess fallback on MemoryError
    def fake_run(*args, **kwargs):
        raise MemoryError("simulated oom")

    monkeypatch.setattr(host_selfcheck.subprocess, "run", fake_run)
    fb = host_selfcheck.check_imports_isolated(Path("."))
    assert fb["ok"] is True and fb["mode"] == "ast_fallback" and fb.get("fallback_reason") == "MemoryError"


def test_route_ledger_bandit_seed_retires_aged_zero_keep_route(monkeypatch, tmp_path):
    monkeypatch.setenv("ETHER_ROUTE_LEDGER", "1")
    monkeypatch.setenv("ETHER_ROUTE_LEDGER_SEED", "1")
    monkeypatch.setenv("ETHER_ROUTE_RETIRE_N", "300")

    # Simulate durable bandit_fix_test.json where sbfl has 0/659, test_import has 6/500
    mdir = tmp_path / "memory" / "learning"
    mdir.mkdir(parents=True)
    bandit_doc = {
        "routes": {
            "sbfl": {"arms": {"no_context": {"n": 400, "passes": 0}, "minimal": {"n": 259, "passes": 0}}},
            "test_import": {"arms": {"no_context": {"n": 500, "passes": 6}}},
        }
    }
    (mdir / "bandit4_fix_test.json").write_text(json.dumps(bandit_doc), encoding="utf-8")

    # Window only has 50 sbfl rows (< 300)
    rows = [{"via": "sbfl", "goal_kind": "fix_test", "kind": "fail"} for _ in range(50)]
    rows += [{"via": "lint", "goal_kind": "lint", "kind": "pass", "tests_ok": True, "regressions": 0}]
    rep = route_ledger.report(tmp_path, rows, n_min=300, probe=200)
    assert rep["sbfl"]["n"] == 659
    assert rep["sbfl"]["retired"] is True
    # test_import had passes > 0 in bandit so it is NOT force-seeded as 0-keep
    assert rep.get("test_import", {}).get("retired", False) is False


def test_dup_temp_escape_helpers(monkeypatch, tmp_path):
    monkeypatch.delenv("ETHER_DUP_TEMP_ESCAPE", raising=False)
    assert sampling.dup_temp_escape_on() is False
    monkeypatch.setenv("ETHER_DUP_TEMP_ESCAPE", "1")
    monkeypatch.setenv("ETHER_DUP_ESCAPE_TEMP", "0.25")
    assert sampling.dup_temp_escape_on() is True
    assert sampling.dup_escape_temp() == 0.25

    rows = [
        {"goal": "g1", "kind": "fail", "dup": False, "note": "tests failed"},
        {"goal": "g1", "kind": "fail", "dup": True, "note": "duplicate reply"},
        {"goal": "g2", "kind": "fail", "dup": False, "note": "tests failed"},
    ]
    assert sampling.had_dup_miss(tmp_path, "g1", rows=rows) is True
    assert sampling.had_dup_miss(tmp_path, "g2", rows=rows) is False
