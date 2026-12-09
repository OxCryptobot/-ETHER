"""Stop the legacy starter tasks. Arm one hidden runner watch. That watch does not run git.

ETHER-Host (scripts/install_host.cmd -> scripts/host_supervisor.py) is the one start
method and is in PROTECTED_TASKS: self-heal never deletes, ends or replaces it.
"""
from __future__ import annotations
import os, subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # hide every child console window on Windows (core/winhide.py)
    import sys as _sys
    _root = str(Path(__file__).resolve().parents[1])
    if _root not in _sys.path:
        _sys.path.insert(0, _root)
    from core import winhide as _winhide  # noqa: F401,E402
except Exception:  # pragma: no cover
    pass

FLAGS = 0x08000000
WATCH = "ETHER-RunnerWatch"
# The ONE start method. Self-heal must never stop it (tests enforce this).
HOST_TASK = "ETHER-Host"
PROTECTED_TASKS = (HOST_TASK, WATCH, "ETHER-Runner")
# Legacy starters that raced the writer or flashed consoles. Removed every tick.
POPUP_TASKS = (
    "ETHER-Ensure",
    "ETHER-keepalive",
    "ETHER-keepalive-5m",
    "ETHER-keepalive-boot",
    "ETHER-Daemon",
    "ETHER-Keepalive-Logon",
    "ETHER-Writer",
    "ETHER-App",
)


def stop_list() -> tuple:
    """Legacy tasks to delete. Never contains a protected name."""
    protected = {name.lower() for name in PROTECTED_TASKS}
    return tuple(name for name in POPUP_TASKS if name.lower() not in protected)


def keepalive_vbs(pyw: Path, keep: Path) -> str:
    """Two real lines. A literal backslash-n is not valid VBScript."""
    return (
        'Set s=CreateObject("WScript.Shell")\n'
        f's.Run """{pyw}"" ""{keep}""", 0, False\n'
    )


def _root() -> Path:
    env = os.environ.get("ETHER_ROOT")
    if env and (Path(env) / "scripts").is_dir():
        return Path(env).resolve()
    win = Path(r"C:\\Users\\Otcde\\ETHER")
    if (win / "scripts").is_dir():
        return win.resolve()
    return Path(__file__).resolve().parents[1]


def watch_python(root: Path) -> Optional[Path]:
    pyw = Path(root) / ".venv" / "Scripts" / "pythonw.exe"
    return pyw if pyw.is_file() else None


def watch_argv(root: Path, pyw: Path) -> List[str]:
    script = Path(root) / "scripts" / "runner_watch.py"
    return [
        "schtasks",
        "/Create",
        "/TN",
        WATCH,
        "/TR",
        f'"{pyw}" "{script}"',
        "/SC",
        "MINUTE",
        "/MO",
        "5",
        "/F",
        "/RL",
        "LIMITED",
    ]


WATCH_FILES = ("runner_watch.py", "start_runner.py", "win_quiet.py")


def install_watch(root: Path) -> List[str]:
    """Copy the watch onto the machine folder. The Actions checkout is not that folder."""
    here = Path(__file__).resolve().parent
    dest_dir = Path(root) / "scripts"
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    for name in WATCH_FILES:
        src = here / name
        dest = dest_dir / name
        if not src.is_file():
            continue
        if src.resolve() != dest.resolve():
            dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        written.append(name)
    return written


def _run(argv: List[str], timeout: int = 30) -> int:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, creationflags=FLAGS)
        return int(p.returncode)
    except Exception:
        return 1

def arm() -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "os": os.name,
        "ok": True,
        "armed": False,
        "note": "observe_only" if os.name != "nt" else "no_pythonw",
    }
    if os.name != "nt":
        return row
    stopped = {}
    for name in stop_list():
        stopped[name] = _run(["schtasks", "/Delete", "/TN", name, "/F"])
    row["stopped"] = stopped
    root = _root()
    row["installed"] = install_watch(root)
    pyw = watch_python(root)
    if pyw is None:
        row["watch"] = {"ok": False, "note": "no_pythonw"}
    else:
        rc = _run(watch_argv(root, pyw))
        row["watch"] = {"ok": rc == 0, "task": WATCH, "rc": rc}
        row["armed"] = rc == 0
        row["note"] = "runner_watch" if rc == 0 else "watch_failed"
    try:
        from scripts.runner_register import register as register_runner
        row["register"] = register_runner()
    except Exception as exc:
        row["register_error"] = type(exc).__name__
    art = root / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "self_heal.json").write_text(__import__("json").dumps(row, indent=2) + "\n", encoding="utf-8")
    return row
