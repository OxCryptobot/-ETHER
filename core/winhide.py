"""Run every child process hidden on Windows (no console popups).

The host runs under pythonw.exe, which has no console. Each console program it starts
(python, git, ruff, pytest, ollama, cmd) would then open its own visible window.
install() makes subprocess.Popen (and so run/call/check_output) and os.system default to
CREATE_NO_WINDOW + SW_HIDE. Grandchildren inherit the hidden console, so nothing pops up.

Set ETHER_SHOW_WINDOWS=1 to turn it off. Idempotent; a no-op off Windows.
"""
from __future__ import annotations

import os
import subprocess

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
DETACHED_PROCESS = 0x00000008
STARTF_USESHOWWINDOW = 0x00000001
SW_HIDE = 0

_MARK = "_ether_winhide"


def hidden_kwargs(kw: dict) -> dict:
    """Return kw with hidden-window flags added (pure, for tests)."""
    kw = dict(kw)
    flags = int(kw.get("creationflags") or 0)
    if not flags & (CREATE_NEW_CONSOLE | DETACHED_PROCESS):
        flags |= CREATE_NO_WINDOW
    kw["creationflags"] = flags
    si_cls = getattr(subprocess, "STARTUPINFO", None)
    if si_cls is not None:
        si = kw.get("startupinfo") or si_cls()
        si.dwFlags |= STARTF_USESHOWWINDOW
        si.wShowWindow = SW_HIDE
        kw["startupinfo"] = si
    return kw


def enabled() -> bool:
    return os.name == "nt" and os.environ.get("ETHER_SHOW_WINDOWS", "") != "1"


def install() -> bool:
    if not enabled() or getattr(subprocess.Popen, _MARK, False):
        return False
    orig_init = subprocess.Popen.__init__

    def __init__(self, *args, **kw):  # noqa: N807
        if len(args) < 13:  # creationflags is not passed positionally
            kw = hidden_kwargs(kw)
        orig_init(self, *args, **kw)

    subprocess.Popen.__init__ = __init__
    setattr(subprocess.Popen, _MARK, True)

    def system(cmd):
        return subprocess.call(cmd, shell=True)

    os.system = system
    return True


install()
