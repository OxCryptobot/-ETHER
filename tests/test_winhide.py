"""Every child process on Windows starts hidden (core/winhide.py)."""
import subprocess

from core import winhide


def test_adds_no_window_flag():
    kw = winhide.hidden_kwargs({"capture_output": True})
    assert kw["creationflags"] & winhide.CREATE_NO_WINDOW
    assert kw["capture_output"] is True


def test_keeps_existing_flags_and_respects_new_console():
    kw = winhide.hidden_kwargs({"creationflags": 0x200})
    assert kw["creationflags"] == 0x200 | winhide.CREATE_NO_WINDOW
    kw = winhide.hidden_kwargs({"creationflags": winhide.CREATE_NEW_CONSOLE})
    assert not kw["creationflags"] & winhide.CREATE_NO_WINDOW


def test_off_windows_or_opt_out_is_noop(monkeypatch):
    monkeypatch.setenv("ETHER_SHOW_WINDOWS", "1")
    assert winhide.enabled() is False
    assert winhide.install() is False


def test_entry_points_import_the_hook():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for rel in ("core/__init__.py", "scripts/__init__.py", "scripts/host_main.py", "scripts/self_heal.py"):
        assert "winhide" in (root / rel).read_text(encoding="utf-8"), rel


def test_subprocess_still_works():
    assert subprocess.run(["python3", "-c", "print(1)"], capture_output=True, text=True).stdout.strip() == "1"
