"""Parse / write back versions.env — the single source of truth for URLs + pins."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

_ASSIGN_RE = re.compile(r'^([A-Z][A-Z0-9_]*)\s*=\s*"([^"]*)"')

# Every key the installer relies on; must be non-empty after loading.
REQUIRED = [
    "TEMPO2_URL", "PSRCHIVE_URL", "DSPSR_URL", "PRESTO_URL", "FFTW_URL", "CFITSIO_URL",
    "PGPLOT_URL", "TEMPO_URL",
    "PY_MCP", "PY_PYDANTIC", "PY_ASTROPY", "PY_PINT", "PY_PSRQPY", "PY_MATPLOTLIB", "PY_NUMPY", "PY_PYTEST",
]


def load(path: Path) -> dict[str, str]:
    """Parse KEY="VALUE" lines (comments and blank lines ignored)."""
    if not path.is_file():
        raise SystemExit(f"cannot find {path} (the installer must live next to versions.env)")
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ASSIGN_RE.match(line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def validate(env: dict[str, str]) -> None:
    missing = [n for n in REQUIRED if not env.get(n)]
    if missing:
        raise SystemExit("versions.env missing or empty: " + ", ".join(missing))


def write_back(path: Path, var: str, value: str) -> None:
    """Rewrite VAR="value" in place (append if absent), tagging the resolved date."""
    if not path.is_file():
        return
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    new_line = f'{var}="{value}"  # resolved {stamp} by install_pulsar_stack.py'
    replaced = False
    out: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _ASSIGN_RE.match(line.strip())
        if m and m.group(1) == var:
            out.append(new_line)
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(new_line)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
