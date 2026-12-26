"""Logging and stateless helpers (standard library only)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Colors + logging
# ---------------------------------------------------------------------------
C_RESET = ""
C_BOLD = ""
C_RED = ""
C_GREEN = ""
C_YELLOW = ""
C_BLUE = ""
C_CYAN = ""
C_DIM = ""

# When True (--dry-run), logs are printed as a compact aligned plan without timestamps.
_PLAN_MODE = False
# Path prefix abbreviated to "$PREFIX" in plan-mode output.
_DISPLAY_PREFIX = ""


def set_plan_mode(on: bool) -> None:
    global _PLAN_MODE
    _PLAN_MODE = on


def set_display_prefix(prefix: str) -> None:
    global _DISPLAY_PREFIX
    _DISPLAY_PREFIX = prefix


def _abbrev(text: str) -> str:
    if _PLAN_MODE and _DISPLAY_PREFIX:
        return text.replace(_DISPLAY_PREFIX, "$PREFIX")
    return text


def setup_colors(no_color: bool) -> None:
    global C_RESET, C_BOLD, C_RED, C_GREEN, C_YELLOW, C_BLUE, C_CYAN, C_DIM
    if no_color or sys.stderr.isatty() is False:
        C_RESET = C_BOLD = C_RED = C_GREEN = C_YELLOW = C_BLUE = C_CYAN = C_DIM = ""
        return
    C_RESET = "\033[0m"
    C_BOLD = "\033[1m"
    C_RED = "\033[31m"
    C_GREEN = "\033[32m"
    C_YELLOW = "\033[33m"
    C_BLUE = "\033[34m"
    C_CYAN = "\033[36m"
    C_DIM = "\033[2m"


class StageFailure(Exception):
    """A stage's build step failed; the engine decides whether to abort or skip."""


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_PLAN_GLYPHS = {"INFO": "·", "OK  ": "✓", "WARN": "!", "ERR ": "✗"}


def _log(level: str, color: str, text: str) -> None:
    if _PLAN_MODE:
        glyph = _PLAN_GLYPHS.get(level, "·")
        print(f"  {color}{glyph}{C_RESET} {_abbrev(text)}", file=sys.stderr)
        return
    print(f"{now_utc()} {color}[{level}]{C_RESET} {text}", file=sys.stderr)


def log_info(text: str) -> None:
    _log("INFO", C_BLUE, text)


def log_ok(text: str) -> None:
    _log("OK  ", C_GREEN, text)


def log_warn(text: str) -> None:
    _log("WARN", C_YELLOW, text)


def log_err(text: str) -> None:
    _log("ERR ", C_RED, text)


def plan(text: str) -> None:
    if _PLAN_MODE:
        print(f"  {C_CYAN}→{C_RESET} {_abbrev(text)}", file=sys.stderr)
    else:
        print(f"{C_CYAN}[plan]{C_RESET} {text}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Stateless helpers
# ---------------------------------------------------------------------------
def cmd_exists(name: str) -> bool:
    return shutil.which(name) is not None


def gcc_version() -> str:
    for flag in ("-dumpfullversion", "-dumpversion"):
        r = subprocess.run(["gcc", flag], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return "unknown"


def sanitize_path(path: str) -> str:
    """Strip conda dirs from PATH and dedupe (order preserved)."""
    keep: list[str] = []
    for p in path.split(":"):
        if not p:
            continue
        if any(tag in p for tag in ("miniconda3", "anaconda3", "miniforge3", "mambaforge")):
            continue
        if p not in keep:
            keep.append(p)
    if not keep:
        return "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    return ":".join(keep)


def nearest_existing(p: str) -> str:
    path = Path(p)
    while not path.exists():
        parent = path.parent
        if parent == path:
            break
        path = parent
    return str(path)


def fs_avail_gb(probe: str) -> int | None:
    """Free space (GB) of the filesystem holding `probe`; None if unparseable."""
    r = subprocess.run(["df", "-Pk", "--", probe], capture_output=True, text=True)
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    if r.returncode != 0 or len(lines) < 2:
        return None
    try:
        kb = int(lines[1].split()[3])
    except (IndexError, ValueError):
        return None
    return kb // 1024 // 1024
