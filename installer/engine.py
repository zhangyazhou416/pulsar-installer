"""Engine — orchestration, markers, env.sh, self-check, lockfile, CLI."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import recipes
from .run import (
    C_BOLD, C_CYAN, C_DIM, C_GREEN, C_RESET, StageFailure, cmd_exists, fs_avail_gb,
    gcc_version, log_err, log_info, log_ok, log_warn, nearest_existing, now_utc, plan,
    sanitize_path, setup_colors, set_display_prefix, set_plan_mode,
)
from . import versions as versions_mod

# pgplot must run before tempo2/psrchive/dspsr: all three probe PGPLOT at
# configure time (and silently disable graphics support when it is missing).
ALL_STAGES = [
    "preflight", "apt-deps", "python-venv", "deps", "tempo", "pgplot", "tempo2",
    "psrchive", "dspsr", "psrcat", "presto", "self-check",
]
OPTIONAL_STAGES = {"tempo", "pgplot", "presto"}

APT_PKGS = [
    "build-essential", "gfortran", "git", "wget", "curl", "ca-certificates",
    "autoconf", "automake", "autoconf-archive", "libtool", "pkg-config", "m4", "patch", "perl", "rsync",
    "python3-dev", "python3-venv", "python3-pip", "libgsl-dev", "libglib2.0-dev",
    "libpng-dev", "libx11-dev", "unzip", "xz-utils", "ninja-build",
]

# Build-dependency package names per package manager (same set of tools, distro names).
_DNF_PKGS = [
    "gcc", "gcc-c++", "make", "gcc-gfortran", "git", "wget", "curl", "ca-certificates",
    "autoconf", "automake", "autoconf-archive", "libtool", "pkgconf-pkg-config", "m4", "patch",
    "perl", "rsync", "python3-devel", "python3-pip", "gsl-devel", "glib2-devel",
    "libpng-devel", "libX11-devel", "unzip", "xz", "ninja-build",
]
_YUM_PKGS = [("pkgconfig" if p == "pkgconf-pkg-config" else p) for p in _DNF_PKGS]
_PACMAN_PKGS = [
    "gcc", "make", "gcc-fortran", "git", "wget", "curl", "ca-certificates",
    "autoconf", "automake", "autoconf-archive", "libtool", "pkgconf", "m4", "patch",
    "perl", "rsync", "python", "python-pip", "gsl", "glib2",
    "libpng", "libx11", "unzip", "xz", "ninja",
]
_ZYPPER_PKGS = [
    "gcc", "gcc-c++", "make", "gcc-fortran", "git", "wget", "curl", "ca-certificates",
    "autoconf", "automake", "autoconf-archive", "libtool", "pkg-config", "m4", "patch",
    "perl", "rsync", "python3-devel", "python3-pip", "gsl-devel", "glib2-devel",
    "libpng16-devel", "libX11-devel", "unzip", "xz", "ninja",
]
PKG_LISTS = {
    "apt-get": APT_PKGS,
    "dnf": _DNF_PKGS,
    "yum": _YUM_PKGS,
    "pacman": _PACMAN_PKGS,
    "zypper": _ZYPPER_PKGS,
}
DISK_MIN_GB = 20
DOWNLOAD_DELAYS = [2, 5, 10]

_PY_SPECS = [
    ("PY_MCP", "mcp"),
    ("PY_PYDANTIC", "pydantic"),
    ("PY_ASTROPY", "astropy"),
    ("PY_PINT", "pint-pulsar"),
    ("PY_PSRQPY", "psrqpy"),
    ("PY_MATPLOTLIB", "matplotlib"),
    ("PY_NUMPY", "numpy"),
]


class Engine:
    def __init__(self, argv: list[str] | None = None):
        self._parse_args(argv)
        setup_colors(self.no_color)
        set_plan_mode(self.dry_run)
        set_display_prefix(str(self.prefix))
        self._stage_log = None
        self._summary: list[tuple[str, str, str]] = []
        self._selfcheck: list[dict] = []
        self._uv_bin: str | None = None
        self._clean_path_cache: str | None = None

    # ------------------------------------------------------------------ CLI
    def _parse_args(self, argv: list[str] | None) -> None:
        p = argparse.ArgumentParser(
            prog="install_pulsar_stack.py",
            description="One-shot source-build installer for the pulsar astronomy stack (per-package layout).",
            add_help=True,
        )
        p.add_argument("--prefix", default=os.environ.get("PULSAR_PREFIX") or os.environ.get("PSRSOFT_DIR") or str(Path.home() / "Pulsar"))
        p.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
        p.add_argument("--with-presto", action="store_true")
        p.add_argument("--without", action="append", default=[])
        p.add_argument("--only", action="append", default=[])
        p.add_argument("--pin-tempo2", default="")
        p.add_argument("--pin-psrchive", default="")
        p.add_argument("--pin-dspsr", default="")
        p.add_argument("--pin-presto", default="")
        p.add_argument("--psrcat-tarball", default="")
        p.add_argument("--src-dir", default="")
        p.add_argument("--env-file", default="")
        p.add_argument("--offline", action="store_true",
                       help="no network: clone repos/tarballs from local dirs; skips apt-deps and git fetch")
        p.add_argument("--local-repos", default="",
                       help="offline: directory of pre-cloned repos (tempo2/, psrchive/, dspsr/, pgplot-autotool/, ...)")
        p.add_argument("--tarball-dir", default="",
                       help="directory containing source tarballs (fftw-*.tar.gz, cfitsio-*.tar.gz, psrcat_pkg*.tar.gz)")
        p.add_argument("--wheel-dir", default="",
                       help="directory of local Python wheels (pip/uv --no-index --find-links)")
        p.add_argument("--python-env", default="venv", metavar="MODE",
                       help="Python environment for the pinned deps: 'venv' (default, create $PREFIX/venv), "
                            "'system' (use python3 on PATH), or a path to a python executable / "
                            "conda env prefix / existing venv prefix")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--yes", "-y", dest="assume_yes", action="store_true")
        p.add_argument("--no-color", action="store_true")
        p.add_argument("--no-shell-rc", action="store_true",
                       help="do not add the auto-source hook for env.sh to ~/.zshrc or ~/.bashrc")
        a = p.parse_args(argv)

        self.prefix = Path(os.path.expanduser(a.prefix))
        self.jobs = a.jobs
        self.with_presto = a.with_presto
        self.without_list = list(a.without)
        self.only_list = self._expand_only(a.only)
        # `--only presto` implies enabling the optional presto stage
        if "presto" in self.only_list:
            self.with_presto = True
        self.psrcat_tarball = os.path.expanduser(a.psrcat_tarball) if a.psrcat_tarball else ""
        self.dry_run = a.dry_run
        self.assume_yes = a.assume_yes
        self.no_color = a.no_color
        self.no_shell_rc = a.no_shell_rc
        self.shell_rc_path: Path | None = None
        self.offline = a.offline
        self.python_env = a.python_env or "venv"
        self.python_env_mode = "venv"
        self.python_exec: Path | None = None
        self.local_repos = self._abspath(Path(a.local_repos)) if a.local_repos else None
        self.tarball_dir = self._abspath(Path(a.tarball_dir)) if a.tarball_dir else None
        self.wheel_dir = self._abspath(Path(a.wheel_dir)) if a.wheel_dir else None

        self.pins = {
            "tempo2": a.pin_tempo2 or "",
            "psrchive": a.pin_psrchive or "",
            "dspsr": a.pin_dspsr or "",
            "presto": a.pin_presto or "",
        }

        if self.jobs < 1:
            raise SystemExit("--jobs must be a positive integer")

        # normalize paths
        self.prefix = self._abspath(self.prefix)
        self.src_dir = self._abspath(Path(os.path.expanduser(a.src_dir))) if a.src_dir else self.prefix / "src"
        self.env_file = self._abspath(Path(os.path.expanduser(a.env_file))) if a.env_file else self.prefix / "env.sh"
        self.env_fish_file = self.env_file.with_suffix(".fish")
        self.shell_kind = "posix"
        self.log_dir = self.prefix / "logs"
        self.stack_dir = self.prefix / ".stack"
        self.versions_env_path = Path(__file__).resolve().parent.parent / "versions.env"
        self._init_python_env()

    def _init_python_env(self) -> None:
        """Resolve --python-env: venv (default), system (python3 on PATH), or a path."""
        val = self.python_env
        if val == "venv":
            self.python_env_mode = "venv"
            return
        if val == "system":
            self.python_env_mode = "system"
            py = shutil.which("python3") or shutil.which("python")
            if py:
                self.python_exec = Path(py)
            return
        self.python_env_mode = "custom"
        p = Path(os.path.expanduser(val))
        found: Path | None = None
        if p.is_dir():
            for cand in (p / "bin/python3", p / "bin/python"):
                if cand.is_file() and os.access(cand, os.X_OK):
                    found = cand
                    break
        elif p.is_file() and os.access(p, os.X_OK):
            found = p
        if found is None:
            raise SystemExit(
                f"--python-env: '{val}' is neither a python executable nor a prefix containing "
                "bin/python (or bin/python3); expected 'venv', 'system', or a path")
        self.python_exec = found

    @staticmethod
    def _abspath(p: Path) -> Path:
        p = Path(os.path.expanduser(str(p)))
        return p if p.is_absolute() else Path.cwd() / p

    def _expand_only(self, raw: list[str]) -> list[str]:
        out: list[str] = []
        for chunk in raw:
            for part in chunk.split(","):
                part = part.strip()
                if part:
                    out.append(part)
        return out

    # ------------------------------------------------------------------ env
    def plan(self, text: str) -> None:
        plan(self._abbrev(text))


    def _comp_include_flags(self) -> str:
        flags = [f"-I{self.prefix}/{s}/include" for s in recipes.COMPONENT_SUBDIRS]
        # pgplot-autotool installs its headers under include/pgplot/ (cpgplot.h, pgplot.h);
        # Meson-based builds (presto) only use find_library(), not pgplot.pc, so add it here.
        flags.append(f"-I{self.prefix}/pgplot/include/pgplot")
        return " ".join(flags)

    def _lib_dirs(self) -> list[str]:
        """All library dirs holding stack libs, including multiarch subdirs."""
        dirs = [f"{self.prefix}/{s}/lib" for s in recipes.COMPONENT_SUBDIRS]
        for d in self._extra_lib_dirs():
            if d not in dirs:
                dirs.append(d)
        return dirs

    def _comp_lib_flags(self) -> str:
        parts = []
        for d in self._lib_dirs():
            parts.append(f"-L{d}")
            parts.append(f"-Wl,-rpath,{d}")
        return " ".join(parts)

    def _clean_path(self) -> str:
        if self._clean_path_cache is None:
            raw = os.environ.get("PATH", "")
            cleaned = sanitize_path(raw)
            self._clean_path_cache = cleaned
            stripped = []
            for p in raw.split(":"):
                if p and p not in cleaned.split(":") and p not in stripped:
                    stripped.append(p)
            if stripped:
                log_info(f"preflight: stripping conda dirs from PATH: {', '.join(stripped)}")
        return self._clean_path_cache

    def build_env(self) -> dict[str, str]:
        env: dict[str, str] = {}
        py_bin = str(self.python_exe().parent)
        bins = [f"{self.prefix}/{s}/bin" for s in recipes.COMPONENT_SUBDIRS] + [py_bin]
        env["PATH"] = ":".join(bins) + ":" + self._clean_path()
        lib_dirs = self._lib_dirs()
        libs = ":".join(lib_dirs)
        env["LD_LIBRARY_PATH"] = self._append_env("LD_LIBRARY_PATH", libs)
        pkg_dirs = [f"{self.prefix}/{s}/lib/pkgconfig" for s in recipes.COMPONENT_SUBDIRS]
        pkg_dirs += [f"{d}/pkgconfig" for d in self._extra_lib_dirs() if f"{d}/pkgconfig" not in pkg_dirs]
        pkg = ":".join(pkg_dirs)
        env["PKG_CONFIG_PATH"] = self._append_env("PKG_CONFIG_PATH", pkg)
        env["CPPFLAGS"] = self._comp_include_flags() + self._existing_flag("CPPFLAGS")
        env["LDFLAGS"] = self._comp_lib_flags() + self._existing_flag("LDFLAGS")
        env["TEMPO2"] = str(self.prefix / "tempo2")
        env["PGPLOT_DIR"] = str(self.prefix / "pgplot")
        return env

    @staticmethod
    def _append_env(var: str, prefix: str) -> str:
        cur = os.environ.get(var)
        return prefix + (":" + cur if cur else "")

    @staticmethod
    def _existing_flag(var: str) -> str:
        cur = os.environ.get(var)
        return " " + cur if cur else ""

    # ------------------------------------------------------------------ run
    def _log_cmd(self, cmd: list[str], cwd: Path | None) -> None:
        line = " ".join(shlex.quote(c) for c in cmd)
        if cwd:
            line = f"(cd {cwd} && {line})"
        print(f"{now_utc()} [run] {line}", file=sys.stderr)

    def _abbrev(self, text: str) -> str:
        """Replace the absolute prefix with $PREFIX for compact, readable plan output."""
        return text.replace(str(self.prefix), "$PREFIX")

    def _plan_cmd(self, cmd: list[str], cwd: Path | None = None) -> None:
        line = " ".join(shlex.quote(c) for c in cmd)
        if cwd:
            line = f"(cd {cwd} && {line})"
        print(f"  {C_CYAN}${C_RESET} {self._abbrev(line)}", file=sys.stderr)

    def run(self, cmd: list[str], cwd: Path | None = None, env: dict | None = None, ok: bool = True) -> bool:
        if self.dry_run:
            self._plan_cmd(cmd, cwd)
            return True
        full_env = {**os.environ, **self.build_env(), **(env or {})}
        self._log_cmd(cmd, cwd)
        proc = subprocess.Popen(
            cmd, cwd=str(cwd) if cwd else None, env=full_env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stderr.write(line)
            if self._stage_log is not None:
                self._stage_log.write(line)
        rc = proc.wait()
        if rc != 0:
            msg = f"command failed (exit={rc}): {' '.join(cmd)}"
            if ok:
                raise StageFailure(msg)
            log_warn(msg)
            return False
        return True

    def _git(self, args: list[str]) -> int:
        if self.dry_run:
            self.plan("git " + " ".join(shlex.quote(a) for a in args))
            return 0
        r = subprocess.run(["git", *args], capture_output=True, text=True)
        if r.returncode != 0:
            err = (r.stderr or r.stdout or "").strip()
            log_warn(f"git {' '.join(args)}: {err[:200]}")
        return r.returncode

    def _git_out(self, args: list[str]) -> str | None:
        r = subprocess.run(["git", *args], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def _git_stream(self, args: list[str]) -> int:
        """Run git with live output (clone/fetch progress) streamed to stderr and the stage log."""
        if self.dry_run:
            self.plan("git " + " ".join(shlex.quote(a) for a in args))
            return 0
        proc = subprocess.Popen(["git", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert proc.stdout is not None
        tty = sys.stderr.isatty()
        wrote_inline = False

        def show(text: str) -> None:
            nonlocal wrote_inline
            if self._stage_log is not None:
                self._stage_log.write(text + "\n")
                self._stage_log.flush()
            if tty:
                sys.stderr.write(f"\r  {text}\x1b[K")
                sys.stderr.flush()
                wrote_inline = True
            else:
                print(f"  {text}", file=sys.stderr)

        buf = ""
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk.decode("utf-8", "replace")
            # git progress updates are separated by \r, messages by \n
            parts = re.split(r"[\r\n]", buf)
            buf = parts.pop()
            for part in parts:
                text = part.strip()
                if text:
                    show(text)
        text = buf.strip()
        if text:
            show(text)
        if tty and wrote_inline:
            sys.stderr.write("\n")
            sys.stderr.flush()
        return proc.wait()

    def run_bootstrap(self, src: Path) -> None:
        if self.dry_run and not src.is_dir():
            self._plan_cmd(["./bootstrap"], cwd=src)
            return
        if (src / "bootstrap").is_file() and os.access(src / "bootstrap", os.X_OK):
            self.run(["./bootstrap"], cwd=src)
        elif (src / "bootstrap").is_file():
            log_warn(f"{src}/bootstrap is not executable; invoking via bash")
            self.run(["bash", "./bootstrap"], cwd=src)
        elif (src / "autogen.sh").is_file():
            log_warn(f"{src} has no bootstrap; using autogen.sh")
            self.run(["bash", "./autogen.sh"], cwd=src)
        else:
            raise StageFailure(f"no bootstrap / autogen.sh found in {src}")

    # stage → (url_key, mirror_key, src_subdir, pin_name)
    _REPO_STAGES = {
        "tempo": ("TEMPO_URL", "TEMPO_MIRROR_URL", "tempo", "tempo"),
        "tempo2": ("TEMPO2_URL", "TEMPO2_MIRROR_URL", "tempo2", "tempo2"),
        "pgplot": ("PGPLOT_URL", "", "pgplot-autotool", "pgplot"),
        "psrchive": ("PSRCHIVE_URL", "PSRCHIVE_MIRROR_URL", "psrchive", "psrchive"),
        "dspsr": ("DSPSR_URL", "DSPSR_MIRROR_URL", "dspsr", "dspsr"),
        "presto": ("PRESTO_URL", "", "presto", "presto"),
    }

    def _repo_info(self, name: str) -> tuple[Path, str] | None:
        spec = self._REPO_STAGES.get(name)
        if spec is None:
            return None
        _url_key, _mirror_key, subdir, pin_name = spec
        return self.src_dir / subdir, self.pinned_ref(pin_name)

    def _checkout_moving_ref(self, dest: Path, ref: str) -> None:
        """Point an existing checkout at the latest remote commit for a moving ref (HEAD/main/master)."""
        target = None
        if ref in ("main", "master"):
            cands = (f"refs/remotes/origin/{ref}", f"refs/heads/{ref}")
        else:  # HEAD / head → the remote's default branch, with main/master fallbacks
            cands = ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master")
        for cand in cands:
            if self._git_out(["-C", str(dest), "rev-parse", "--verify", "--quiet", f"{cand}^{{commit}}"]):
                target = cand
                break
        if target is None:
            log_warn(f"cannot resolve a remote branch for moving ref '{ref}' in {dest}; using the current checkout")
            return
        if self._git(["-C", str(dest), "checkout", "-f", "--detach", target]) != 0:
            log_warn(f"could not update {dest} to {target}")

    def _sync_existing_repo(self, name: str) -> None:
        """Refresh an existing checkout BEFORE the marker check, so moving refs / new pins are seen."""
        if self.dry_run or self.offline:
            return
        info = self._repo_info(name)
        if info is None:
            return
        dest, ref = info
        if not (dest / ".git").is_dir():
            return
        if self._git_stream(["-C", str(dest), "fetch", "--all", "--tags", "--prune", "--progress"]) != 0:
            log_warn(f"git fetch failed (offline?); continuing with the local objects in {dest}")
        if self.is_moving_ref(ref):
            self._checkout_moving_ref(dest, ref)

    @staticmethod
    def _is_git_repo(p: Path) -> bool:
        return (p / ".git").is_dir() or ((p / "HEAD").is_file() and (p / "objects").is_dir())

    @staticmethod
    def _submodule_paths(repo: Path) -> list[str]:
        gm = repo / ".gitmodules"
        if not gm.is_file():
            return []
        out: list[str] = []
        for line in gm.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*path\s*=\s*(.+?)\s*$", line)
            if m:
                out.append(m.group(1))
        return out

    def _missing_submodules(self, repo: Path) -> list[str]:
        """Recursively list submodule paths (from .gitmodules) that are missing or empty."""
        missing: list[str] = []
        for rel in self._submodule_paths(repo):
            sub = repo / rel
            if not sub.is_dir() or not any(sub.iterdir()):
                missing.append(rel)
            else:
                missing.extend(f"{rel}/{m}" for m in self._missing_submodules(sub))
        return missing

    def _update_submodules(self, dest: Path, label: str) -> None:
        """Populate git submodules (online mode) — psrchive/dspsr need .build-commons, Util/meal, ..."""
        if not (dest / ".gitmodules").is_file():
            return
        log_info(f"{label}: initializing git submodules (recursive) ...")
        if self._git_stream(["-C", str(dest), "submodule", "update", "--init", "--recursive"]) != 0:
            raise StageFailure(
                f"{label}: git submodule update failed. If GitHub/GitLab is unreachable, "
                "pre-download the repo with submodules checked out "
                "(git submodule update --init --recursive) and install with "
                "--offline --local-repos DIR")
        missing = self._missing_submodules(dest)
        if missing:
            raise StageFailure(f"{label}: submodules still missing after update: {' '.join(missing)}")

    def _copy_local_submodules(self, src_repo: Path, dest: Path) -> None:
        """A local clone does not carry submodule working trees (e.g. psrchive/dspsr
        .build-commons); copy them from the pre-downloaded checkout, without .git metadata."""
        for rel in self._submodule_paths(dest):
            s = src_repo / rel
            d = dest / rel
            if not s.is_dir():
                continue
            if d.exists() and any(d.iterdir()):
                continue
            log_info(f"offline: copying submodule '{rel}' from local repo")
            shutil.copytree(
                s, d, symlinks=True, dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(".git"),
            )

    def _find_local_repo(self, name: str) -> Path | None:
        roots = ([self.local_repos] if self.local_repos else []) + [self.src_dir]
        for root in roots:
            for n in (name, name + ".git"):
                c = root / n
                if c.is_dir() and self._is_git_repo(c):
                    return c
        return None

    def _ensure_repo_offline(self, dest: Path, ref: str, label: str) -> None:
        if (dest / ".svn").is_dir():
            log_info(f"reusing existing svn checkout: {dest}")
            return
        if not (dest / ".git").is_dir():
            local = self._find_local_repo(dest.name)
            roots = ([self.local_repos] if self.local_repos else []) + [self.src_dir]
            if local is None:
                raise StageFailure(
                    f"offline: no pre-downloaded repo for {label} (looked for '{dest.name}' under "
                    + ", ".join(str(r) for r in roots)
                    + "); pass --local-repos DIR or --src-dir pointing at your local clones")
            if dest.exists():
                log_warn(f"{dest} exists but is not a git checkout; removing and re-cloning")
                shutil.rmtree(dest, ignore_errors=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            log_info(f"offline: cloning {label} from local repo: {local}")
            if self._git_stream(["clone", "--progress", str(local), str(dest)]) != 0:
                raise StageFailure(f"offline local clone failed: {local} -> {dest}")
            self._copy_local_submodules(local, dest)
        else:
            log_info(f"reusing existing repo: {dest} (offline: no fetch)")
        if self.is_moving_ref(ref):
            self._checkout_moving_ref(dest, ref)
        elif self._git(["-C", str(dest), "checkout", "-f", ref]) != 0:
            head = self.resolve_repo_ref(dest, "HEAD")
            log_warn(
                f"offline: pinned ref '{ref}' for {label} is not available in the local repo "
                f"(nothing was fetched); keeping the local checkout at {head}. "
                f"Pass --pin-{label.split(' ')[0]} <local ref> to select another commit.")
        missing = self._missing_submodules(dest)
        if missing:
            raise StageFailure(
                f"offline: {label} is missing submodule content: {' '.join(missing)}. "
                "The pre-downloaded repo must have its submodules checked out "
                "(git submodule update --init --recursive) so the installer can copy them.")

    def ensure_repo(self, dest: Path, url: str, mirror: str, ref: str, label: str) -> None:
        if self.dry_run:
            if self.offline:
                local = self._find_local_repo(dest.name)
                self.plan(f"offline: clone '{local or '<MISSING local repo ' + dest.name + '>'}' → '{dest}', "
                     f"checkout '{ref}' (fallback: local HEAD)")
            else:
                self.plan(f"git clone '{url}' → '{dest}' (mirror fallback: {mirror or 'none'}), checkout '{ref}'")
            return
        if self.offline:
            self._ensure_repo_offline(dest, ref, label)
            return
        if (dest / ".svn").is_dir():
            log_info(f"reusing existing svn checkout: {dest}")
            return
        if not (dest / ".git").is_dir():
            if dest.exists():
                log_warn(f"{dest} exists but is not a git checkout; removing and re-cloning")
                shutil.rmtree(dest, ignore_errors=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            log_info(f"cloning {label}: {url}")
            if self._git_stream(["clone", "--progress", url, str(dest)]) != 0:
                if mirror:
                    log_warn(f"primary clone failed, trying mirror: {mirror}")
                    shutil.rmtree(dest, ignore_errors=True)
                    if self._git_stream(["clone", "--progress", mirror, str(dest)]) != 0:
                        raise StageFailure(f"mirror clone failed too: {mirror}")
                else:
                    raise StageFailure(f"clone failed and no mirror configured: {url}")
        else:
            log_info(f"reusing existing repo: {dest}")
            if self._git_stream(["-C", str(dest), "fetch", "--all", "--tags", "--prune", "--progress"]) != 0:
                log_warn("git fetch failed (offline?); continuing with the local objects")
        if self.is_moving_ref(ref):
            self._checkout_moving_ref(dest, ref)
        else:
            if self._git(["-C", str(dest), "checkout", "-f", ref]) != 0:
                raise StageFailure(f"checkout failed: {ref}")
        self._update_submodules(dest, label)

    def resolve_repo_ref(self, dest: Path, ref: str) -> str:
        if self.dry_run:
            return ref
        out = self._git_out(["-C", str(dest), "rev-parse", f"{ref}^{{commit}}"])
        if out:
            return out.strip()
        if self.offline:
            # Offline: a pin missing from the pre-downloaded repo means we build the local HEAD.
            # Return its SHA (not the pin) so markers/lockfile record what was actually built.
            head = self._git_out(["-C", str(dest), "rev-parse", "HEAD"])
            if head:
                return head.strip()
        # Online: never fall back to HEAD: an unresolvable ref must stay distinct from the
        # resolved SHA stored in the stage marker, otherwise a changed pin would be skipped silently.
        return ref

    @staticmethod
    def is_moving_ref(ref: str) -> bool:
        return ref in ("HEAD", "head", "main", "master")

    def write_back_ref(self, var: str, value: str) -> None:
        if self.offline:
            log_info(f"offline mode: not writing {var} back to versions.env")
            return
        if not self.versions_env_path.is_file():
            return
        versions_mod.write_back(self.versions_env_path, var, value)
        log_ok(f"wrote {var} back to versions.env: {value}")

    @staticmethod
    def _sha256(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _is_tar_gz(name: str) -> bool:
        if name.endswith(".part"):
            name = name[:-5]
        return name.endswith((".tar.gz", ".tgz"))

    @staticmethod
    def _archive_error(path: Path) -> str | None:
        """Return an error string if a .tar.gz is truncated/corrupt, else None."""
        if not Engine._is_tar_gz(path.name):
            return None
        try:
            # stream-decompress the whole gzip stream: catches truncation + CRC errors
            with gzip.open(path, "rb") as gz:
                while gz.read(1 << 20):
                    pass
            with tarfile.open(path, "r:gz") as tf:
                tf.getmembers()
        except (EOFError, OSError, tarfile.TarError) as e:
            return f"{type(e).__name__}: {e}"
        return None

    def _tarball_search_dirs(self) -> list[Path]:
        dirs: list[Path] = []
        if self.tarball_dir:
            dirs.append(self.tarball_dir)
        dirs += [self.src_dir, Path.home() / "Downloads", Path.cwd()]
        seen: set[str] = set()
        out: list[Path] = []
        for d in dirs:
            r = str(d)
            if r not in seen:
                seen.add(r)
                out.append(d)
        return out

    def _find_local_tarball(self, name: str) -> Path | None:
        for d in self._tarball_search_dirs():
            c = d / name
            if c.is_file():
                return c
        return None

    def ensure_tarball(self, url: str, dest: Path, expected_sha256: str = "") -> None:
        """Provide `dest`: download online, or copy from local dirs in offline mode; verify sha256."""
        expected = (expected_sha256 or "").strip().lower()
        if self.dry_run:
            if not dest.is_file():
                if self.offline:
                    src = self._find_local_tarball(dest.name)
                    if src is None:
                        log_warn(f"offline: {dest.name} not found in "
                                 f"{', '.join(str(d) for d in self._tarball_search_dirs())}")
                        self.plan(f"offline: {dest.name} MISSING — put it under --tarball-dir or --src-dir")
                    else:
                        self.plan(f"offline: copy {src} → {dest}")
                else:
                    self.download_with_retry(url, dest, expected)
            return
        if dest.is_file() and expected:
            actual = self._sha256(dest)
            if actual != expected:
                if self.offline:
                    raise StageFailure(
                        f"sha256 mismatch for {dest.name}: expected {expected}, got {actual} "
                        "(offline: cannot re-download; fix the local file or pin)")
                log_warn(f"{dest.name}: sha256 mismatch (expected {expected[:12]}…, got {actual[:12]}…); re-downloading")
                dest.unlink()
        if dest.is_file():
            err = self._archive_error(dest)
            if err:
                if self.offline:
                    raise StageFailure(
                        f"offline: cached {dest} is corrupt/truncated ({err}); delete it and re-copy a good archive")
                log_warn(f"cached {dest.name} is corrupt/truncated ({err}); deleting and re-downloading")
                dest.unlink()
        if not dest.is_file():
            if self.offline:
                src = self._find_local_tarball(dest.name)
                if src is None:
                    raise StageFailure(
                        f"offline mode: {dest.name} not found in "
                        f"{', '.join(str(d) for d in self._tarball_search_dirs())}; "
                        "pass --tarball-dir DIR or place it under --src-dir")
                if expected:
                    actual = self._sha256(src)
                    if actual != expected:
                        raise StageFailure(f"sha256 mismatch for {src}: expected {expected}, got {actual}")
                err = self._archive_error(src)
                if err:
                    raise StageFailure(f"offline: {src} is corrupt/truncated ({err}); re-download it")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                log_ok(f"offline: copied {src} → {dest}")
            else:
                self.download_with_retry(url, dest, expected)

    def download_with_retry(self, url: str, dest: Path, expected_sha256: str = "") -> None:
        if self.dry_run:
            self.plan(f"curl -fL '{url}' → '{dest}' (3 retries with 2/5/10s backoff)")
            return
        if self.offline:
            raise StageFailure(f"offline mode: network download disabled ({url})")
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        req = urllib.request.Request(url, headers={"User-Agent": "pulsar-stack-installer/2.0"})
        expected = (expected_sha256 or "").strip().lower()
        for attempt in range(1, 4):
            log_info(f"download (attempt {attempt}/3): {url}")
            try:
                with urllib.request.urlopen(req, timeout=3600) as r, open(part, "wb") as f:
                    shutil.copyfileobj(r, f)
                    written = f.tell()
                    clen = r.headers.get("Content-Length")
                if clen and clen.strip().isdigit() and written != int(clen):
                    raise IOError(f"truncated download: got {written} of {clen} bytes")
                if expected:
                    actual = self._sha256(part)
                    if actual != expected:
                        raise IOError(f"sha256 mismatch: expected {expected}, got {actual}")
                err = self._archive_error(part)
                if err:
                    raise IOError(f"corrupt/truncated archive: {err}")
                part.replace(dest)
                return
            except Exception as e:  # noqa: BLE001
                log_warn(f"download failed: {e}")
                part.unlink(missing_ok=True)
                if attempt < 3:
                    delay = DOWNLOAD_DELAYS[attempt - 1]
                    log_warn(f"retrying in {delay}s: {url}")
                    time.sleep(delay)
        raise StageFailure(f"download failed after 3 attempts: {url}")

    def archive_install(self, archive: Path, dest: Path) -> None:
        if self.dry_run:
            self.plan(f"extract {archive} → {dest}")
            return
        self.src_dir.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=self.src_dir, prefix=".extract."))
        try:
            try:
                with tarfile.open(archive, "r:gz") as tf:
                    try:
                        tf.extractall(tmp, filter="data")
                    except TypeError:  # py < 3.12
                        tf.extractall(tmp)
            except (tarfile.TarError, EOFError, OSError) as e:
                raise StageFailure(
                    f"failed to extract {archive}: {e} "
                    f"(the archive may be truncated/corrupt; delete it and re-run)"
                ) from e
            tops = sorted(tmp.iterdir())
            dest.mkdir(parents=True, exist_ok=True)
            if len(tops) == 1 and tops[0].is_dir() and not tops[0].is_symlink():
                shutil.copytree(tops[0], dest, dirs_exist_ok=True)
            else:
                shutil.copytree(tmp, dest, dirs_exist_ok=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ------------------------------------------------------------------ shared pieces
    def install_t2runtime(self, repo: Path) -> None:
        rt = self.prefix / "tempo2"
        if (rt / "clock").is_dir() and (rt / "ephemerides").is_dir():
            log_ok(f"T2runtime already present ({rt}), skipping")
            return
        if self.dry_run:
            self.plan(f"rsync {repo}/T2runtime/ → {rt} (TEMPO2 runtime data)")
            return
        if not (repo / "T2runtime").is_dir():
            log_warn(f"no T2runtime/ directory in the repo; the tempo2 binary works but lacks clock/ephemeris data")
            return
        rt.mkdir(parents=True, exist_ok=True)
        shutil.copytree(repo / "T2runtime", rt, dirs_exist_ok=True, symlinks=True)
        if (rt / "clock").is_dir():
            log_ok(f"T2runtime ready: {rt}")
        else:
            log_warn(f"no clock/ found after the T2runtime sync; inspect {rt} manually")

    def select_dspsr_backends(self, src: Path) -> None:
        if self.dry_run:
            self.plan(f"writing backend selection: {src}/backends.list ← {' '.join(recipes.DSPSR_BACKENDS)}")
            return
        (src / "backends.list").write_text(" ".join(recipes.DSPSR_BACKENDS) + "\n", encoding="utf-8")
        log_info(f"wrote {src}/backends.list ({' '.join(recipes.DSPSR_BACKENDS)})")

    def find_uv(self) -> None:
        uv = shutil.which("uv")
        if uv and not any(t in uv for t in ("miniconda3", "anaconda3", "miniforge3", "mambaforge")):
            self._uv_bin = uv
        elif (Path.home() / ".local/bin/uv").is_file() and os.access(Path.home() / ".local/bin/uv", os.X_OK):
            self._uv_bin = str(Path.home() / ".local/bin/uv")
        else:
            for cand in ("miniconda3", "anaconda3", "mambaforge"):
                c = Path.home() / cand / "bin/uv"
                if c.is_file() and os.access(c, os.X_OK):
                    self._uv_bin = str(c)
                    log_warn(f"only found uv inside a conda dir: {c} (consider installing a standalone uv)")
                    break
        if self._uv_bin:
            log_info(f"uv: {self._uv_bin}")
        else:
            log_warn("uv not found; falling back to python3 -m venv")

    def venv_python(self) -> Path:
        return self.prefix / "venv/bin/python"

    def python_exe(self) -> Path:
        """Interpreter that owns the pinned Python deps (venv python or the chosen env)."""
        return self.python_exec if self.python_exec is not None else self.venv_python()

    def venv_pip(self, specs: list[str]) -> None:
        wheel_args: list[str] = []
        if self.wheel_dir:
            wheel_args = ["--no-index", "--find-links", str(self.wheel_dir)]
        elif self.offline:
            log_warn("offline mode without --wheel-dir: pip may fail unless the packages are cached locally")
        if self.python_env_mode != "venv":
            py = str(self.python_exe())
            cmd = [py, "-m", "pip", "install", *wheel_args, *specs]
            if self.dry_run:
                self.run(cmd)
                return
            if self.run(cmd, ok=False):
                return
            if self.python_env_mode == "system" and os.geteuid() != 0:
                log_warn("system python pip failed; retrying with --user")
                if self.run([*cmd, "--user"], ok=False):
                    return
            raise StageFailure(
                f"pip install failed for {py}. If this is a system Python managed by "
                "EXTERNALLY-MANAGED (PEP 668), use a conda env or existing venv via "
                "--python-env /path/to/env, or the default --python-env venv.")
        if self.dry_run:
            if self._uv_bin:
                self.run([self._uv_bin, "pip", "install", "--python", str(self.venv_python()), *wheel_args, *specs])
            else:
                self.run([str(self.venv_python()), "-m", "pip", "install", *wheel_args, *specs])
            return
        if self._uv_bin:
            try:
                self.run([self._uv_bin, "pip", "install", "--python", str(self.venv_python()), *wheel_args, *specs])
                return
            except StageFailure:
                log_warn("uv pip install failed; falling back to the venv's pip")
        pip = self.prefix / "venv/bin/pip"
        if pip.is_file():
            try:
                self.run([str(pip), "install", *wheel_args, *specs])
                return
            except StageFailure:
                log_warn("venv pip install failed; falling back to python -m pip")
        self.run([str(self.venv_python()), "-m", "pip", "install", *wheel_args, *specs])

    def python_pkg_specs(self) -> list[str]:
        specs = []
        for key, name in _PY_SPECS:
            v = self.versions.get(key)
            if v:
                specs.append(f"{name}=={v}")
        if self.versions.get("PY_PYTEST"):
            specs.append(f"pytest{self.versions['PY_PYTEST']}")
        return specs

    # ------------------------------------------------------------------ pinned refs
    def pinned_ref(self, name: str) -> str:
        pin = self.pins.get(name)
        if pin:
            return pin
        env_key = {
            "tempo": "TEMPO_REF", "tempo2": "TEMPO2_REF", "psrchive": "PSRCHIVE_REF",
            "dspsr": "DSPSR_REF", "pgplot": "PGPLOT_REF", "presto": "PRESTO_TAG",
        }.get(name)
        if env_key:
            defaults = {"presto": "v5.2.0", "pgplot": "5.2.2-9"}
            return self.versions.get(env_key) or defaults.get(name, "HEAD")
        return "-"

    def repo_dir(self, name: str) -> Path | None:
        mapping = {
            "tempo": "tempo", "tempo2": "tempo2", "pgplot": "pgplot-autotool",
            "psrchive": "psrchive", "dspsr": "dspsr", "presto": "presto",
        }
        return self.src_dir / mapping[name] if name in mapping else None

    def current_ref(self, name: str) -> str:
        repo = self.repo_dir(name)
        if repo is None:
            return "-"
        ref = self.pinned_ref(name)
        if (repo / ".git").is_dir():
            return self.resolve_repo_ref(repo, ref)
        return ref

    # ------------------------------------------------------------------ stages
    def stage_preflight(self) -> None:
        os.environ["LC_ALL"] = "C"
        os.environ["LANG"] = "C"
        tools = ("gcc", "g++", "make", "git", "sha256sum", "awk") + (() if self.offline else ("curl",))
        for tool in tools:
            if not cmd_exists(tool):
                raise SystemExit(f"preflight: missing {tool} (build-essential/git are installed by apt-deps)")
        if not cmd_exists("gfortran"):
            log_warn("preflight: gfortran not found (needed by psrchive/tempo2; installed in the apt-deps stage)")
        log_info(f"toolchain: gcc {gcc_version()} | jobs={self.jobs}")

        probe = nearest_existing(str(self.prefix))
        avail = fs_avail_gb(probe)
        if avail is not None:
            if avail < DISK_MIN_GB:
                raise SystemExit(f"preflight: {probe} has only {avail}GB free; at least {DISK_MIN_GB}GB is required")
            log_ok(f"disk headroom: {probe} has {avail}GB free (>= {DISK_MIN_GB}GB)")
        else:
            log_warn(f"preflight: cannot probe free space of {probe}; skipping the disk check")

        if not self.dry_run:
            for sub in ["src", "logs", ".stack"] + recipes.COMPONENT_SUBDIRS:
                (self.prefix / sub).mkdir(parents=True, exist_ok=True)
            share = self.prefix / "share/pulsar-stack"
            share.mkdir(parents=True, exist_ok=True)
            (share / "build-info.txt").write_text(
                "generated_by: install_pulsar_stack.py\n"
                f"generated_at: {now_utc()}\n"
                f"prefix: {self.prefix}\n"
                f"jobs: {self.jobs}\n"
                f"gcc: {gcc_version()}\n"
                f"path: {os.environ.get('PATH')}\n",
                encoding="utf-8",
            )

    @staticmethod
    def _pkg_manager() -> str | None:
        for name in ("apt-get", "dnf", "yum", "pacman", "zypper"):
            if cmd_exists(name):
                return name
        return None

    @staticmethod
    def _system_install_cmds(pm: str, pkgs: list[str], sudo: list[str]) -> list[list[str]]:
        if pm == "apt-get":
            return [[*sudo, "apt-get", "update"], [*sudo, "apt-get", "install", "-y", *pkgs]]
        if pm in ("dnf", "yum"):
            return [[*sudo, pm, "install", "-y", *pkgs]]
        if pm == "pacman":
            return [[*sudo, "pacman", "-Sy", "--needed", "--noconfirm", *pkgs]]
        if pm == "zypper":
            return [[*sudo, "zypper", "--non-interactive", "install", *pkgs]]
        raise SystemExit(f"unsupported package manager: {pm}")

    def stage_apt_deps(self) -> None:
        pm = self._pkg_manager()
        if pm is None:
            raise SystemExit(
                "apt-deps: no supported package manager found (apt-get / dnf / yum / pacman / zypper). "
                "Install the build deps manually, then re-run with --without apt-deps:\n  "
                + " ".join(APT_PKGS))
        pkgs = PKG_LISTS[pm]
        log_info(f"system package manager: {pm} ({len(pkgs)} packages)")
        if self.dry_run:
            sudo = [] if os.geteuid() == 0 else (["sudo"] if cmd_exists("sudo") else [])
            for c in self._system_install_cmds(pm, pkgs, sudo):
                self.run(c)
            return
        sudo = [] if os.geteuid() == 0 else (["sudo"] if cmd_exists("sudo") else None)
        if sudo is None:
            raise SystemExit("apt-deps: not root and no sudo available; install manually and skip with --without apt-deps")
        if not self.assume_yes and not sys.stdin.isatty():
            raise SystemExit("apt-deps: non-interactive environment detected; re-run with --yes")
        env = {"DEBIAN_FRONTEND": "noninteractive"} if pm == "apt-get" else None
        for c in self._system_install_cmds(pm, pkgs, sudo):
            self.run(c, env=env)

    def stage_python_venv(self) -> None:
        if self.python_env_mode == "venv":
            self._ensure_venv()
        else:
            if self.python_exec is None:
                raise SystemExit(
                    f"python-venv: --python-env {self.python_env} could not resolve to a python executable "
                    "(no python3 found on PATH?)")
            log_info(f"using existing Python environment ({self.python_env_mode}): {self.python_exec}")
            if not self.dry_run and not self.run([str(self.python_exec), "-m", "pip", "--version"], ok=False):
                raise SystemExit(
                    f"python-venv: {self.python_exec} has no working pip; install pip for that interpreter "
                    "or use --python-env venv")
        specs = self.python_pkg_specs()
        log_info(f"installing Python deps (exact pins from versions.env): {' '.join(specs)}")
        self.venv_pip(specs)
        if not self.dry_run and self.python_env_mode == "venv":
            subprocess.run([str(self.venv_python()), "-m", "ensurepip", "--upgrade"], capture_output=True)
        log_ok(f"python env ready: {self.python_exe()}")

    def _ensure_venv(self) -> None:
        self.find_uv()
        vpy = self.venv_python()
        if not vpy.is_file():
            created = False
            if self._uv_bin and not self.dry_run:
                if self.run([self._uv_bin, "venv", "--python", self.versions.get("VENV_PYTHON", "3.12"), str(self.prefix / "venv")], ok=False):
                    created = True
            if not created and not self.dry_run:
                py3 = shutil.which("python3.12") or shutil.which("python3")
                if not py3:
                    raise SystemExit("python-venv: no usable uv and no python3 found; cannot create the venv")
                # Debian/Ubuntu split venv/ensurepip into the python3.X-venv package
                if not self.run([py3, "-c", "import venv, ensurepip"], ok=False):
                    raise SystemExit(
                        f"python-venv: {py3} cannot create a virtualenv because ensurepip is missing. "
                        f"Install the matching venv package (e.g. `apt install python3.12-venv`, "
                        f"or set --without apt-deps and install it yourself) or install `uv`, "
                        f"which creates venvs without ensurepip.")
                self.run([py3, "-m", "venv", str(self.prefix / "venv")])
        else:
            log_info(f"reusing existing venv: {self.prefix}/venv")
        if not self.dry_run and not vpy.is_file():
            raise SystemExit("python-venv: venv creation failed")
        self.python_exec = vpy

    def stage_deps(self) -> None:
        recipes.build_fftw(self)
        recipes.build_cfitsio(self)

    def stage_tempo(self) -> None:
        recipes.build_tempo(self)

    def stage_tempo2(self) -> None:
        recipes.build_tempo2(self)

    def stage_pgplot(self) -> None:
        recipes.build_pgplot(self)

    def stage_psrchive(self) -> None:
        recipes.build_psrchive(self)

    def stage_dspsr(self) -> None:
        recipes.build_dspsr(self)

    def stage_psrcat(self) -> None:
        recipes.build_psrcat(self)

    def stage_presto(self) -> None:
        recipes.build_presto(self)

    # ------------------------------------------------------------------ self-check
    def probe(self, exe: Path, arg_specs: list[str]) -> str | None:
        if not exe.is_file() or not os.access(exe, os.X_OK):
            return None
        bad_prefixes = ("error", "usage", "unrecognized", "invalid option", "unknown", "not found")
        fallback: str | None = None
        for spec in arg_specs:
            args = shlex.split(spec)
            r = subprocess.run([str(exe), *args], capture_output=True, text=True, stdin=subprocess.DEVNULL)
            out = (r.stdout or "").strip() or (r.stderr or "").strip()
            first = next((ln.strip() for ln in out.splitlines() if ln.strip()), None)
            if not first:
                continue
            if r.returncode == 0:
                return first[:60]
            # Some tools (tempo2 -v, psrcat -v) print the version but exit non-zero
            if first.lower().startswith(bad_prefixes):
                continue
            if fallback is None:
                fallback = first[:60]
        return fallback

    def _record_sc(self, name: str, ok: bool, version: str, path: str) -> None:
        self._selfcheck.append({"component": name, "available": ok, "version": version or None, "path": path or None})

    def stage_self_check(self) -> None:
        log_info("probing versions component by component, then writing selfcheck.json and env.sh")
        if self.dry_run:
            self.plan("probe tempo2/psrchive/dspsr/psrcat/python env; write selfcheck.json + env.sh")
            return

        # tempo2
        t2 = self.prefix / "tempo2/bin/tempo2"
        v = self.probe(t2, ["-v", "-V", "--version"])
        self._record_sc("tempo2", v is not None, v or "", str(t2))
        if not (self.prefix / "tempo2/clock").is_dir():
            log_warn(f"self-check: no clock/ under TEMPO2={self.prefix}/tempo2")

        # classic tempo (optional): binary + $TEMPO/tempo.cfg + valid data paths
        t_bin = self.prefix / "tempo/bin/tempo"
        t_cfg = self.prefix / "tempo/tempo.cfg"
        t_avail = t_bin.is_file() and os.access(t_bin, os.X_OK) and t_cfg.is_file()
        t_ver = ""
        if t_avail:
            t_ver = self.probe(t_bin, ["-v"]) or ""
            bad_paths: list[str] = []
            for raw in t_cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = raw.split()
                if len(parts) >= 2 and parts[0].upper() in ("CLKDIR", "PARDIR", "EPHDIR", "OBSYS"):
                    if not Path(parts[1]).exists():
                        bad_paths.append(parts[1])
            if bad_paths:
                log_warn(f"self-check: tempo.cfg references missing paths: {', '.join(bad_paths)}")
                t_avail = False
        elif not (self.stack_dir / "tempo.skipped").is_file():
            log_warn(f"self-check: tempo runtime incomplete under {self.prefix}/tempo "
                     "(bin/tempo or tempo.cfg missing)")
        self._record_sc("tempo", t_avail, t_ver, str(t_bin))

        # psrchive / dspsr / psrcat
        for name, exe, specs in [
            ("psrchive", self.prefix / "psrchive/bin/psrchive", ["--version", "-V"]),
            ("dspsr", self.prefix / "dspsr/bin/dspsr", ["--version", "-V"]),
            ("psrcat", self.prefix / "psrcat/bin/psrcat", ["-v", "-V", "--version"]),
        ]:
            v = self.probe(exe, specs)
            if v is None:
                log_warn(f"{name} probe failed")
            self._record_sc(name, v is not None, v or "", str(exe))

        # PGPLOT itself + the pgplot-enabled tools of tempo2/psrchive/dspsr
        pg = self.prefix / "pgplot"
        pg_ok = self._pgplot_present() and (pg / "libexec/pgplot/grfont.dat").is_file()
        pg_ver = ""
        pc = pg / "lib/pkgconfig/pgplot.pc"
        if pc.is_file():
            m = re.search(r"^version=(.+)$", pc.read_text(encoding="utf-8", errors="replace"), re.M)
            if m:
                pg_ver = m.group(1).strip()
        self._record_sc("pgplot", pg_ok, pg_ver, str(pg))
        if not pg_ok:
            log_warn(f"self-check: PGPLOT not found under {pg} (graphics tools not built)")
        plug_dir = self.prefix / "tempo2/plugins"
        pg_tools: list[tuple[str, Path, bool, str]] = []
        for name, rel in (("psrchive(pgplot)", "psrchive/bin/psrplot"),
                          ("dspsr(pgplot)", "dspsr/bin/searchplot")):
            exe = self.prefix / rel
            ok = exe.is_file() and os.access(exe, os.X_OK)
            pg_tools.append((name, exe, ok, exe.name if ok else ""))
        t2_ok = any(plug_dir.glob("plotMany_*.t2")) if plug_dir.is_dir() else False
        pg_tools.append(("tempo2(pgplot)", plug_dir, t2_ok, "plotMany plugin" if t2_ok else ""))
        for name, target, ok, ver in pg_tools:
            if pg_ok and not ok:
                log_warn(f"self-check: {name} missing at {target} (built without PGPLOT?)")
            self._record_sc(name, ok, ver, str(target))

        # Python (pint + astropy)
        vpy = self.python_exe()
        if vpy.is_file():
            r = subprocess.run(
                [str(vpy), "-c", "import astropy, pint; print('astropy %s / pint-pulsar %s' % (astropy.__version__, pint.__version__))"],
                capture_output=True, text=True, stdin=subprocess.DEVNULL,
            )
            ok = r.returncode == 0
            self._record_sc("python(pint+astropy)", ok, (r.stdout.strip().splitlines() or [""])[0][:60] if ok else "", str(vpy))
        else:
            self._record_sc("python(pint+astropy)", False, "", str(vpy))
            log_warn(f"python interpreter missing: {vpy}")

        # PRESTO (optional)
        if self.with_presto:
            skipped = self.stack_dir / "presto.skipped"
            presto_done = self.marker_path("presto")
            if skipped.is_file() and not presto_done.is_file():
                self._record_sc("presto", False, "skipped (see presto.skipped)", str(skipped))
            elif (self.prefix / "presto/bin/prepfold").is_file():
                self._record_sc("presto", True, "(C tools installed)", str(self.prefix / "presto/bin/prepfold"))
            else:
                self._record_sc("presto", False, "", str(self.prefix / "presto/bin"))

        self.write_selfcheck_json()
        self.write_stack_lock()
        self.write_env_file()

    def write_selfcheck_json(self) -> None:
        out = self.prefix / "share/pulsar-stack/selfcheck.json"
        if self.dry_run:
            self.plan(f"write {out}")
            return
        out.parent.mkdir(parents=True, exist_ok=True)
        checked_at = now_utc()
        components = [{**c, "checked_at": checked_at} for c in self._selfcheck]
        report = {"generator": "install_pulsar_stack.py", "prefix": str(self.prefix),
                  "checked_at": checked_at, "components": components}
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log_ok(f"self-check report: {out}")

    def write_stack_lock(self) -> None:
        out = self.prefix / "share/pulsar-stack/stack.lock"
        if self.dry_run:
            self.plan(f"write {out}")
            return
        components: dict[str, dict] = {}
        for name in ("tempo", "tempo2", "pgplot", "psrchive", "dspsr", "presto"):
            url = self.versions.get(f"{name.upper()}_URL") or ""
            ref = self.pinned_ref(name)
            resolved = self.current_ref(name)
            components[name] = {"url": url, "ref": ref, "resolved_sha": resolved}
        for name, key in (("fftw", "FFTW_VERSION"), ("cfitsio", "CFITSIO_VERSION"), ("psrcat", "PSRCAT_VERSION")):
            components[name] = {"version": self.versions.get(key, ""), "resolved_sha": None}
        selfcheck = {c["component"]: ("ok" if c["available"] else "failed") for c in self._selfcheck}
        lock = {"generator": "install_pulsar_stack.py", "prefix": str(self.prefix),
                "offline": self.offline, "created_at": now_utc(),
                "components": components, "selfcheck": selfcheck}
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log_ok(f"stack lockfile: {out}")

    # ------------------------------------------------------------------ env.sh
    def _extra_lib_dirs(self) -> list[str]:
        """Existing multiarch lib subdirs (e.g. meson's presto/lib/x86_64-linux-gnu)."""
        out: list[str] = []
        for s in recipes.COMPONENT_SUBDIRS:
            base = self.prefix / s / "lib"
            if not base.is_dir():
                continue
            for sub in sorted(base.iterdir()):
                if sub.is_dir() and sub.name != "pkgconfig":
                    out.append(str(sub))
        return out

    def env_fish_body(self) -> str:
        """Fish-syntax equivalent of env.sh (fish cannot source POSIX sh)."""
        L: list[str] = []
        p = str(self.prefix)
        L.append(f"# Generated by install_pulsar_stack.py at {now_utc()}")
        L.append(f"# Usage (fish): source {self.env_fish_file}")
        L.append(f'set -gx PULSAR_PREFIX "{p}"')
        L.append('set -gx PSRSOFT_DIR "$PULSAR_PREFIX"')
        L.append(f"for p in {' '.join(recipes.COMPONENT_SUBDIRS)}")
        L.append('    if test -d "$PULSAR_PREFIX/$p/bin"; set -gx PATH "$PULSAR_PREFIX/$p/bin" $PATH; end')
        L.append('    if test -d "$PULSAR_PREFIX/$p/lib"; set -gx LD_LIBRARY_PATH "$PULSAR_PREFIX/$p/lib" $LD_LIBRARY_PATH; end')
        L.append('    if test -d "$PULSAR_PREFIX/$p/lib/pkgconfig"; set -gx PKG_CONFIG_PATH "$PULSAR_PREFIX/$p/lib/pkgconfig" $PKG_CONFIG_PATH; end')
        L.append("end")
        extra = self._extra_lib_dirs()
        if extra:
            L.append("# extra lib dirs (multiarch, e.g. meson installs like presto's lib/x86_64-linux-gnu)")
            L.append("for libdir in " + " ".join(shlex.quote(d) for d in extra))
            L.append('    if test -d "$libdir"; set -gx LD_LIBRARY_PATH "$libdir" $LD_LIBRARY_PATH; end')
            L.append('    if test -d "$libdir/pkgconfig"; set -gx PKG_CONFIG_PATH "$libdir/pkgconfig" $PKG_CONFIG_PATH; end')
            L.append("end")
        if self.python_env_mode == "venv":
            L.append('if test -d "$PULSAR_PREFIX/venv/bin"; set -gx PATH "$PULSAR_PREFIX/venv/bin" $PATH; end')
            L.append('set -gx PULSAR_PYTHON "$PULSAR_PREFIX/venv/bin/python"')
        else:
            py_bin = str(self.python_exe().parent)
            L.append(f'if test -d "{py_bin}"; set -gx PATH "{py_bin}" $PATH; end')
            L.append(f'set -gx PULSAR_PYTHON "{self.python_exe()}"')
        L.append("if test -d /usr/local/cuda")
        L.append('    set -q CUDA_HOME; or set -gx CUDA_HOME /usr/local/cuda')
        L.append('    if test -d "$CUDA_HOME/bin"; set -gx PATH "$CUDA_HOME/bin" $PATH; end')
        L.append('    if test -d "$CUDA_HOME/lib64"; set -gx LD_LIBRARY_PATH "$CUDA_HOME/lib64" $LD_LIBRARY_PATH; end')
        L.append('    if test -d "$CUDA_HOME/lib64/pkgconfig"; set -gx PKG_CONFIG_PATH "$CUDA_HOME/lib64/pkgconfig" $PKG_CONFIG_PATH; end')
        L.append("end")
        L.append('set -gx TEMPO2 "$PULSAR_PREFIX/tempo2"')
        L.append('set -gx TEMPO "$PULSAR_PREFIX/tempo"')
        L.append('set -gx PSRCAT_FILE "$PULSAR_PREFIX/psrcat/psrcat.db"')
        L.append('set -gx PGPLOT_DIR "$PULSAR_PREFIX/pgplot"')
        L.append("set -gx PGPLOT_DEV /xwindow")
        if self.python_env_mode == "venv":
            L.append('# Activate Python as needed: source "$PULSAR_PREFIX/venv/bin/activate.fish"')
        else:
            L.append(f"# Python environment in use: {self.python_exe()}")
        return "\n".join(L) + "\n"

    def env_sh_body(self) -> str:
        L: list[str] = []
        L.append(f"# Generated by install_pulsar_stack.py at {now_utc()}")
        L.append(f"# Usage: source {self.env_file}")
        L.append(f"export PULSAR_PREFIX={shlex.quote(str(self.prefix))}")
        L.append('export PSRSOFT_DIR="$PULSAR_PREFIX"')
        L.append(f"for p in {' '.join(recipes.COMPONENT_SUBDIRS)}; do")
        L.append('  [ -d "$PULSAR_PREFIX/$p/bin" ] && PATH="$PULSAR_PREFIX/$p/bin:$PATH"')
        L.append('  [ -d "$PULSAR_PREFIX/$p/lib" ] && LD_LIBRARY_PATH="$PULSAR_PREFIX/$p/lib:${LD_LIBRARY_PATH:-}"')
        L.append('  [ -d "$PULSAR_PREFIX/$p/lib/pkgconfig" ] && PKG_CONFIG_PATH="$PULSAR_PREFIX/$p/lib/pkgconfig:${PKG_CONFIG_PATH:-}"')
        L.append("done")
        extra = self._extra_lib_dirs()
        if extra:
            L.append("# extra lib dirs (multiarch, e.g. meson installs like presto's lib/x86_64-linux-gnu)")
            L.append("for libdir in " + " ".join(shlex.quote(d) for d in extra) + "; do")
            L.append('  [ -d "$libdir" ] && LD_LIBRARY_PATH="$libdir:${LD_LIBRARY_PATH:-}"')
            L.append('  [ -d "$libdir/pkgconfig" ] && PKG_CONFIG_PATH="$libdir/pkgconfig:${PKG_CONFIG_PATH:-}"')
            L.append("done")
        if self.python_env_mode == "venv":
            L.append('[ -d "$PULSAR_PREFIX/venv/bin" ] && PATH="$PULSAR_PREFIX/venv/bin:$PATH"')
            L.append('export PULSAR_PYTHON="$PULSAR_PREFIX/venv/bin/python"')
        else:
            py_bin = str(self.python_exe().parent)
            L.append(f'[ -d "{py_bin}" ] && PATH="{py_bin}:$PATH"')
            L.append(f"export PULSAR_PYTHON={shlex.quote(str(self.python_exe()))}")
        L.append('# CUDA toolkit (nvcc / libcudart; dspsr is built with CUDA when /usr/local/cuda exists)')
        L.append('if [ -d /usr/local/cuda ]; then')
        L.append('  export CUDA_HOME="${CUDA_HOME:-/usr/local/cuda}"')
        L.append('  [ -d "$CUDA_HOME/bin" ] && PATH="$CUDA_HOME/bin:$PATH"')
        L.append('  [ -d "$CUDA_HOME/lib64" ] && LD_LIBRARY_PATH="$CUDA_HOME/lib64:${LD_LIBRARY_PATH:-}"')
        L.append('  [ -d "$CUDA_HOME/lib64/pkgconfig" ] && PKG_CONFIG_PATH="$CUDA_HOME/lib64/pkgconfig:${PKG_CONFIG_PATH:-}"')
        L.append('fi')
        L.append("export PATH LD_LIBRARY_PATH PKG_CONFIG_PATH")
        L.append('export TEMPO2="$PULSAR_PREFIX/tempo2"')
        L.append('export TEMPO="$PULSAR_PREFIX/tempo"')
        L.append('export PSRCAT_FILE="$PULSAR_PREFIX/psrcat/psrcat.db"')
        L.append('export PGPLOT_DIR="$PULSAR_PREFIX/pgplot"')
        L.append("export PGPLOT_DEV=/xwindow")
        if self.python_env_mode == "venv":
            L.append('# Activate Python as needed: source "$PULSAR_PREFIX/venv/bin/activate"')
        else:
            L.append(f'# Python environment in use: {self.python_exe()}')
        return "\n".join(L) + "\n"

    _RC_BEGIN = "# >>> pulsar-stack (install_pulsar_stack.py) >>>"
    _RC_END = "# <<< pulsar-stack (install_pulsar_stack.py) <<<"

    def _detect_shell_rc(self) -> Path:
        """Pick the user's shell rc from $SHELL: ~/.zshrc, ~/.bashrc or fish config.fish."""
        shell = os.environ.get("SHELL", "")
        name = Path(shell).name if shell else ""
        home = Path.home()
        if name == "fish":
            self.shell_kind = "fish"
            xdg = os.environ.get("XDG_CONFIG_HOME")
            cfg = Path(xdg) if xdg else home / ".config"
            return cfg / "fish/config.fish"
        self.shell_kind = "posix"
        if name == "zsh":
            return home / ".zshrc"
        if name == "bash":
            return home / ".bashrc"
        if (home / ".zshrc").is_file() and not (home / ".bashrc").is_file():
            return home / ".zshrc"
        return home / ".bashrc"

    @staticmethod
    def _display_path(p: Path) -> str:
        try:
            return "$HOME/" + str(p.relative_to(Path.home()))
        except ValueError:
            return str(p)

    def install_shell_hook(self) -> None:
        """Add an idempotent block to the user's shell rc so env is sourced automatically."""
        if self.no_shell_rc:
            return
        rc = self.shell_rc_path or self._detect_shell_rc()
        self.shell_rc_path = rc
        if self.shell_kind == "fish":
            target = self._display_path(self.env_fish_file)
            block = (
                f"{self._RC_BEGIN}\n"
                f'if test -f "{target}"; source "{target}"; end\n'
                f"{self._RC_END}\n"
            )
        else:
            target = self._display_path(self.env_file)
            block = (
                f"{self._RC_BEGIN}\n"
                f'if [ -f "{target}" ]; then source "{target}"; fi\n'
                f"{self._RC_END}\n"
            )
        if self.dry_run:
            self.plan(f"add auto-source hook to {self._abbrev(str(rc))}:\n"
                      f"      {C_DIM}│{C_RESET} source {target}")
            return
        existing = rc.read_text(encoding="utf-8") if rc.is_file() else ""
        start = existing.find(self._RC_BEGIN)
        end = existing.find(self._RC_END)
        if start != -1 and end != -1 and end > start:
            end += len(self._RC_END)
            if existing[end:end + 1] == "\n":
                end += 1
            new_text = existing[:start] + block + existing[end:]
        else:
            sep = "" if (not existing or existing.endswith("\n")) else "\n"
            new_text = existing + sep + ("\n" if existing else "") + block
        if new_text == existing:
            log_info(f"shell hook already up to date: {rc}")
            return
        rc.parent.mkdir(parents=True, exist_ok=True)
        rc.write_text(new_text, encoding="utf-8")
        log_ok(f"shell hook: {rc} will source {target} on every new shell")

    def write_env_file(self) -> None:
        if self.dry_run:
            self.plan(f"write env file {self.env_file}:")
            for line in self.env_sh_body().splitlines():
                print(f"      {C_DIM}│{C_RESET} {line}", file=sys.stderr)
            self.plan(f"write fish env file {self.env_fish_file}")
            self.install_shell_hook()
            return
        self.env_file.parent.mkdir(parents=True, exist_ok=True)
        self.env_file.write_text(self.env_sh_body(), encoding="utf-8")
        os.chmod(self.env_file, 0o644)
        self.env_fish_file.write_text(self.env_fish_body(), encoding="utf-8")
        os.chmod(self.env_fish_file, 0o644)
        log_ok(f"env file: {self.env_file} (+ {self.env_fish_file.name} for fish)")
        self.install_shell_hook()

    # ------------------------------------------------------------------ stage framework
    def stage_mode(self, name: str) -> str:
        return "optional" if name in OPTIONAL_STAGES else "required"

    def stage_selected(self, name: str) -> bool:
        if name == "apt-deps" and self.offline:
            log_warn("offline mode: skipping apt-deps (install the build dependencies beforehand)")
            return False
        if name == "presto" and not self.with_presto:
            return False
        if self.only_list:
            return name in self.only_list
        return name not in self.without_list

    def _pgplot_present(self) -> bool:
        """True when PGPLOT is installed in the prefix (mirrors recipes._pgplot_installed)."""
        lib = self.prefix / "pgplot/lib"
        return any((lib / n).exists() for n in ("libcpgplot.so", "libcpgplot.a"))

    def stage_spec(self, name: str) -> str:
        v = self.versions
        if name == "preflight":
            return f"preflight|v2|prefix={self.prefix}"
        if name == "apt-deps":
            pm = self._pkg_manager() or "none"
            return f"apt-deps|v3|pm={pm}|" + " ".join(PKG_LISTS.get(pm, APT_PKGS))
        if name == "python-venv":
            if self.python_env_mode == "venv":
                penv = f"venv:{v.get('VENV_PYTHON')}"
            else:
                penv = f"{self.python_env_mode}:{self.python_exe()}"
            return f"python-venv|v3|env={penv}|{' '.join(self.python_pkg_specs())}"
        if name == "deps":
            return f"deps|v2|fftw={v.get('FFTW_VERSION')}|cfitsio={v.get('CFITSIO_VERSION')}|prefix={self.prefix}"
        if name == "tempo":
            return f"tempo|v3|{v.get('TEMPO_URL')}|prefix={self.prefix}/tempo"
        if name == "tempo2":
            # pgplot=... invalidates the marker so tempo2 is reconfigured when PGPLOT appears/disappears
            return (f"tempo2|v3|{v.get('TEMPO2_URL')}|{v.get('TEMPO2_MIRROR_URL', '')}"
                    f"|prefix={self.prefix}/tempo2|pgplot={int(self._pgplot_present())}")
        if name == "pgplot":
            return f"pgplot|v2|{v.get('PGPLOT_URL')}|ref={v.get('PGPLOT_REF', '')}"
        if name == "psrchive":
            return (f"psrchive|v3|{v.get('PSRCHIVE_URL')}|{v.get('PSRCHIVE_MIRROR_URL', '')}"
                    f"|prefix={self.prefix}/psrchive|pgplot={int(self._pgplot_present())}")
        if name == "dspsr":
            cuda = "yes" if Path("/usr/local/cuda").is_dir() else "no"
            return (f"dspsr|v3|{v.get('DSPSR_URL')}|{v.get('DSPSR_MIRROR_URL', '')}"
                    f"|backends={' '.join(recipes.DSPSR_BACKENDS)}|prefix={self.prefix}/dspsr"
                    f"|cuda={cuda}|pgplot={int(self._pgplot_present())}")
        if name == "psrcat":
            return f"psrcat|v2|tarball={self.psrcat_tarball or '<auto>'}"
        if name == "presto":
            return f"presto|v2|{v.get('PRESTO_URL')}|tag={v.get('PRESTO_TAG', '')}|prefix={self.prefix}/presto"
        if name == "self-check":
            # Include the upstream stage markers so installing/changing any component
            # forces the self-check (and thus selfcheck.json / stack.lock) to re-run.
            marks = []
            for s in ALL_STAGES:
                if s == "self-check":
                    continue
                m = self.marker_path(s)
                if m.is_file():
                    marks.append(f"{s}={self.spec_hash(m.read_text(encoding='utf-8'))}")
            return f"self-check|v3|env={self.env_file}|presto={int(self.with_presto)}|" + ";".join(marks)
        return f"{name}|v2"

    def spec_hash(self, s: str) -> str:
        return hashlib.sha256(s.encode("utf-8")).hexdigest()

    def marker_path(self, name: str) -> Path:
        return self.stack_dir / f"{name}.done"

    def marker_up_to_date(self, name: str, hash_: str) -> bool:
        m = self.marker_path(name)
        if not m.is_file():
            return False
        data = {}
        for line in m.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, _, val = line.partition("=")
                data[k] = val
        if data.get("spec") != hash_:
            return False
        return data.get("ref") == self.current_ref(name)

    def write_marker(self, name: str, hash_: str) -> None:
        m = self.marker_path(name)
        m.parent.mkdir(parents=True, exist_ok=True)
        m.write_text(
            f"# install_pulsar_stack.py stage marker\nstage={name}\nspec={hash_}\n"
            f"ref={self.current_ref(name)}\ncreated={now_utc()}\n",
            encoding="utf-8",
        )

    def _record_summary(self, name: str, status: str, note: str) -> None:
        self._summary.append((name, status, note))

    def run_stage(self, name: str) -> None:
        idx = ALL_STAGES.index(name) + 1 if name in ALL_STAGES else 0
        total = len(ALL_STAGES)
        if not self.stage_selected(name):
            if self.dry_run:
                print(f"  {C_DIM}– [{idx}/{total}] {name}: skipped{C_RESET}", file=sys.stderr)
            else:
                log_info(f"==> skipping stage {name} (not selected)")
            self._record_summary(name, "SKIP", "not selected")
            return
        mode = self.stage_mode(name)
        func = getattr(self, f"stage_{name.replace('-', '_')}", None)
        if func is None:
            raise SystemExit(f"internal error: stage function for {name} not found")

        # Refresh any existing checkout BEFORE the marker check so that moving refs
        # (HEAD/main/master) and newly fetched pins are visible to current_ref().
        self._sync_existing_repo(name)

        hash_ = self.spec_hash(self.stage_spec(name))
        if self.marker_up_to_date(name, hash_):
            if self.dry_run:
                print(f"  {C_GREEN}✓{C_RESET} [{idx}/{total}] {name}: already done, inputs unchanged "
                      f"(marker: {self._abbrev(str(self.marker_path(name)))})", file=sys.stderr)
            else:
                log_ok(f"==> stage {name} already done and inputs unchanged, skipping (marker: {self.marker_path(name)})")
            self._record_summary(name, "SKIP", "marker hit")
            return

        log_path = self.log_dir / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{name}.log"
        if not self.dry_run:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_info(f"==> [{name}] starting (mode={mode}, log: {log_path})")
            self._stage_log = open(log_path, "w", encoding="utf-8")  # noqa: SIM115
        else:
            print(f"\n{C_BOLD}{C_CYAN}[{idx}/{total}] {name}{C_RESET}  {C_DIM}(dry-run){C_RESET}", file=sys.stderr)
            self._stage_log = None

        try:
            try:
                func()
            except StageFailure as e:
                if mode == "optional":
                    log_warn(f"optional stage {name} failed ({e}); writing {self.stack_dir}/{name}.skipped and continuing")
                    if not self.dry_run:
                        skip = self.stack_dir / f"{name}.skipped"
                        skip.parent.mkdir(parents=True, exist_ok=True)
                        skip.write_text(
                            f"stage={name}\nfailed_at={now_utc()}\nnote={e}\n"
                            "note=optional stage; its failure does not affect the other components\n",
                            encoding="utf-8",
                        )
                    self._record_summary(name, "FAIL*", "optional stage skipped, see log")
                    return
                raise SystemExit(f"stage {name} failed: {e} (log: {log_path})") from e
        finally:
            if self._stage_log is not None:
                self._stage_log.close()
                self._stage_log = None

        if self.dry_run:
            self._record_summary(name, "PLAN", "dry-run")
        else:
            skip = self.stack_dir / f"{name}.skipped"
            if skip.is_file():
                skip.unlink()  # stale failure marker from an earlier attempt
            self.write_marker(name, hash_)
            self._record_summary(name, "OK", f"log: {log_path}")
            log_ok(f"==> [{name}] done")

    # ------------------------------------------------------------------ summary
    def print_summary(self) -> None:
        print(f"\n{C_BOLD}================ Install Summary ================{C_RESET}", file=sys.stderr)
        width = max((len(n) for n, _, _ in self._summary), default=12)
        print(f"{C_BOLD}{'Stage':<{width}}  {'Status':<6}  Note{C_RESET}", file=sys.stderr)
        print(f"{'-' * width}  {'-' * 6}  {'-' * 4}", file=sys.stderr)
        for name, status, note in self._summary:
            print(f"{name:<{width}}  {status:<6}  {self._abbrev(note)}", file=sys.stderr)
        if self._selfcheck:
            print(f"\n{C_BOLD}Component self-check:{C_RESET}", file=sys.stderr)
            print(f"{C_BOLD}{'Component':<22} {'Avail':<6} {'Version':<42} Path{C_RESET}", file=sys.stderr)
            print(f"{'-' * 22} {'-' * 6} {'-' * 42} {'-' * 4}", file=sys.stderr)
            for c in self._selfcheck:
                print(f"{c['component']:<22} {'yes' if c['available'] else 'no':<6} {c['version'] or '':<42} {self._abbrev(c['path'] or '')}", file=sys.stderr)
        print(f"\n{C_BOLD}>>> REMINDER: activate the environment in your CURRENT shell{C_RESET}", file=sys.stderr)
        if self.no_shell_rc:
            print(f"    source {self.env_file}", file=sys.stderr)
        else:
            rc = self.shell_rc_path or self._detect_shell_rc()
            env_target = self.env_fish_file if self.shell_kind == "fish" else self.env_file
            print(f"    source {self._display_path(rc)}    # hook was added to {rc}", file=sys.stderr)
            print(f"    # or open a new terminal; or directly: source {env_target}", file=sys.stderr)
        if self.dry_run:
            print("    (dry-run: the hook will be written when you run for real)", file=sys.stderr)

    # ------------------------------------------------------------------ main
    def run_all(self) -> None:
        os.environ["LC_ALL"] = "C"
        os.environ["LANG"] = "C"
        self._versions = versions_mod.load(self.versions_env_path)
        versions_mod.validate(self._versions)
        self.versions = self._versions

        log_info(f"install_pulsar_stack.py: prefix={self.prefix} jobs={self.jobs} src={self.src_dir} env={self.env_file}")
        if self.python_env_mode != "venv":
            if self.python_exec is not None:
                log_info(f"python env: {self.python_env_mode} ({self.python_exec})")
            else:
                log_info(f"python env: {self.python_env_mode} (unresolved)")
        self._clean_path()  # log conda PATH stripping once, up front
        if self.only_list:
            log_info(f"running only stages: {' '.join(self.only_list)}")
        if self.without_list:
            log_info(f"skipping stages: {' '.join(self.without_list)}")
        if self.with_presto:
            log_info("PRESTO: enabled (optional stage; failure only warns)")
        if self.offline:
            log_info(
                "OFFLINE mode: no network; local repos="
                f"{self.local_repos or '<none>'} tarballs={self.tarball_dir or '<src-dir/Downloads/cwd>'}"
                + (f" wheels={self.wheel_dir}" if self.wheel_dir else ""))
        if self.dry_run:
            log_warn("DRY-RUN: printing the plan only; no directories created, no apt, no network")

        for s in self.without_list + self.only_list:
            if s not in ALL_STAGES:
                raise SystemExit(f"invalid stage name: {s} (valid: {' '.join(ALL_STAGES)})")

        if not self.offline and self.stage_selected("apt-deps") and not self.dry_run and not self.assume_yes:
            self._confirm_apt()

        for s in ALL_STAGES:
            self.run_stage(s)

        self.write_env_file()
        self.print_summary()

    def _confirm_apt(self) -> None:
        pm = self._pkg_manager() or "system package manager"
        n = len(PKG_LISTS.get(pm, APT_PKGS))
        if not sys.stdin.isatty():
            raise SystemExit(f"about to install system deps via {pm}, but this is a non-interactive environment; add --yes")
        try:
            reply = input(f"About to install {n} system packages via {pm}. Continue? [y/N] ")
        except EOFError:
            raise SystemExit("installation cancelled") from None
        if reply.strip().lower() not in ("y", "yes"):
            raise SystemExit("installation cancelled")


def main(argv: list[str] | None = None) -> None:
    Engine(argv).run_all()
