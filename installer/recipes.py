"""Per-component build recipes — the domain knowledge that must not drift.

Each build_* function takes an Engine (ctx) and raises StageFailure on error.
The heavy patches (dspsr's psrchive API compat) are kept here, idempotently.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .run import StageFailure, log_info, log_ok, log_warn

# Install subdirs under PREFIX (--prefix / PGPLOT_DIR / $TEMPO2 targets).
COMPONENT_SUBDIRS = [
    "fftw", "cfitsio", "pgplot", "tempo", "tempo2", "psrchive", "dspsr", "psrcat", "presto",
]

DSPSR_BACKENDS = [
    "apsr", "asp", "bcpm", "bpsr", "caspsr", "cpsr2", "cpsr", "dummy", "fits", "gmrt",
    "guppi", "kat", "lbadr64", "lbadr", "lump", "lwa", "mark4", "mark5", "maxim", "mwa",
    "pdev", "pmdaq", "s2", "sigproc", "spda1k", "spigot", "vdif", "uwb",
]

# m4 macros dspsr's bootstrap borrows from the psrchive tree's .build-commons/autoconf/.
# x11.m4 is required by pgplot.m4 (SWIN_LIB_PGPLOT AC_REQUIREs SWIN_LIB_X11).
PSRCHIVE_M4 = [
    "ac_pkg_swig.m4", "ac_python_devel.m4", "compiler.m4", "debug.m4", "getopt_long.m4",
    "cfitsio.m4", "pgplot.m4", "x11.m4", "local.m4", "package.m4", "tempo2.m4",
]


def _pref(ctx, subdir: str) -> str:
    return str(ctx.prefix / subdir)


def _pgplot_installed(ctx) -> bool:
    lib = ctx.prefix / "pgplot/lib"
    return any((lib / n).exists() for n in ("libcpgplot.so", "libcpgplot.a"))


def _check_pgplot_detected(ctx, src: Path, component: str) -> None:
    """Verify configure enabled PGPLOT when pgplot is installed in the prefix.

    psrchive/tempo2/dspsr use SWIN_LIB_PGPLOT, which probes -I$PGPLOT_DIR and
    -L$PGPLOT_DIR.  pgplot-autotool installs into include/pgplot/ and lib/, so
    detection relies on CPPFLAGS/LDFLAGS from Engine.build_env().  Without them
    configure silently disables PGPLOT and skips/omits pgplot-only tools
    (psrchive psrplot/pav, dspsr searchplot, tempo2 plot plugins).
    """
    if ctx.dry_run:
        return
    hdr = src / "config.h"
    if not hdr.is_file():
        log_warn(f"{component}: no config.h at {hdr}; cannot verify PGPLOT detection")
        return
    text = hdr.read_text(encoding="utf-8", errors="replace")
    detected = re.search(r"^\s*#\s*define\s+HAVE_PGPLOT\b", text, re.M) is not None
    if detected:
        log_ok(f"{component}: PGPLOT detected ({ctx.prefix}/pgplot)")
    elif _pgplot_installed(ctx):
        raise StageFailure(
            f"{component}: PGPLOT is installed at {ctx.prefix}/pgplot but configure did not "
            "detect it (PGPLOT graphics tools would be silently disabled). Check that CPPFLAGS "
            f"contains -I{ctx.prefix}/pgplot/include/pgplot and LDFLAGS contains "
            f"-L{ctx.prefix}/pgplot/lib.")
    else:
        log_warn(f"{component}: PGPLOT not installed; building without PGPLOT graphics support")


# ---------------------------------------------------------------------------
# deps: fftw (single precision) + cfitsio (reentrant)
# ---------------------------------------------------------------------------
def build_fftw(ctx) -> None:
    ver = ctx.versions.get("FFTW_VERSION") or "3.2.2"
    lib = ctx.prefix / "fftw/lib"
    if (lib / "libfftw3f.so").exists() or (lib / "libfftw3f.a").exists():
        log_ok("fftw single-precision library already present, skipping")
        return
    tgz = ctx.src_dir / f"fftw-{ver}.tar.gz"
    src = ctx.src_dir / f"fftw-{ver}"
    ctx.ensure_tarball(ctx.versions["FFTW_URL"], tgz, ctx.versions.get("FFTW_SHA256", ""))
    shutil.rmtree(src, ignore_errors=True)
    ctx.archive_install(tgz, src)
    cfg = ["./configure", "--enable-shared", "--enable-float"]
    if platform.machine().lower() in ("x86_64", "amd64", "i386", "i686"):
        cfg.append("--enable-sse")
    cfg += ["--disable-dependency-tracking", f"--prefix={_pref(ctx, 'fftw')}"]
    ctx.run(cfg, cwd=src)
    ctx.run(["make", "clean"], cwd=src)
    ctx.run(["make", f"-j{ctx.jobs}"], cwd=src)
    ctx.run(["make", "install"], cwd=src)


def build_cfitsio(ctx) -> None:
    ver = ctx.versions.get("CFITSIO_VERSION") or "3.49"
    lib = ctx.prefix / "cfitsio/lib"
    if (lib / "libcfitsio.so").exists() or (lib / "libcfitsio.a").exists():
        log_ok("cfitsio already present, skipping")
        return
    tgz = ctx.src_dir / f"cfitsio-{ver}.tar.gz"
    src = ctx.src_dir / f"cfitsio-{ver}"
    ctx.ensure_tarball(ctx.versions["CFITSIO_URL"], tgz, ctx.versions.get("CFITSIO_SHA256", ""))
    shutil.rmtree(src, ignore_errors=True)
    ctx.archive_install(tgz, src)
    ctx.run(["./configure", f"--prefix={_pref(ctx, 'cfitsio')}", "--enable-reentrant"], cwd=src)
    ctx.run(["make", "clean"], cwd=src)
    ctx.run(["make", f"-j{ctx.jobs}"], cwd=src)
    ctx.run(["make", "shared"], cwd=src)
    ctx.run(["make", "install"], cwd=src)


# ---------------------------------------------------------------------------
# tempo (classic, optional)
# ---------------------------------------------------------------------------
def _install_tempo_runtime(ctx, src: Path) -> None:
    """Install tempo's runtime config/data into $PREFIX/tempo ($TEMPO).

    `make install` in tempo only installs the binaries (tempo, print_resid).
    tempo at runtime reads $TEMPO/tempo.cfg and expects tempo.hlp, obsys.dat
    plus the clock/, ephem/ and tzpar/ data directories next to it.  The
    configure-generated tempo.cfg embeds @abs_top_srcdir@ paths (the build
    source tree), so rewrite them to the installed prefix.
    """
    dest = ctx.prefix / "tempo"
    dest.mkdir(parents=True, exist_ok=True)

    cfg_src = src / "tempo.cfg"
    if not cfg_src.is_file():
        raise StageFailure(f"tempo: {cfg_src} was not generated by configure")
    paths = {
        "CLKDIR": str(dest / "clock") + "/",
        "PARDIR": str(dest / "tzpar") + "/",
        "EPHDIR": str(dest / "ephem") + "/",
        "OBSYS": str(dest / "obsys.dat"),
    }
    out_lines: list[str] = []
    seen: set[str] = set()
    for raw in cfg_src.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw.split(None, 2)
        key = parts[0].upper() if parts else ""
        if key in paths and not raw.lstrip().startswith("#"):
            comment = parts[2] if len(parts) > 2 else ""
            line = f"{parts[0]:<15}{paths[key]}"
            if comment:
                line += "      " + comment
            out_lines.append(line)
            seen.add(key)
        else:
            out_lines.append(raw)
    missing = [k for k in paths if k not in seen]
    if missing:
        log_warn(f"tempo: tempo.cfg has no {', '.join(missing)} entries to rewrite")
    (dest / "tempo.cfg").write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    for name in ("tempo.hlp", "obsys.dat"):
        f = src / name
        if f.is_file():
            shutil.copy2(f, dest / name)
        else:
            log_warn(f"tempo: runtime file {name} not found in {src}")

    skip = {"Makefile", "Makefile.am", "Makefile.in", ".cvsignore"}
    for sub in ("clock", "ephem", "tzpar"):
        sdir, ddir = src / sub, dest / sub
        if not sdir.is_dir():
            log_warn(f"tempo: data directory {sdir} missing")
            continue
        ddir.mkdir(parents=True, exist_ok=True)
        copied = 0
        for f in sorted(sdir.iterdir()):
            if f.is_file() and f.name not in skip and not f.name.startswith("."):
                shutil.copy2(f, ddir / f.name)
                copied += 1
        log_info(f"tempo: installed {copied} files → {ddir}")
    log_ok(f"tempo runtime installed in {dest} (tempo.cfg paths rewritten to {dest})")


def build_tempo(ctx) -> None:
    src = ctx.src_dir / "tempo"
    ref = ctx.pinned_ref("tempo")
    ctx.ensure_repo(src, ctx.versions["TEMPO_URL"], "", ref, "tempo")
    resolved = ctx.resolve_repo_ref(src, ref)
    log_info(f"tempo @ {resolved}")
    if ctx.is_moving_ref(ref) and not ctx.dry_run:
        ctx.write_back_ref("TEMPO_REF", resolved)
    # upstream has no bootstrap; ./prepare is a csh script that just runs autoreconf --install
    ctx.run(["autoreconf", "--install"], cwd=src)
    ctx.run(["./configure", f"--prefix={_pref(ctx, 'tempo')}"], cwd=src)
    ctx.run(["make", f"-j{ctx.jobs}"], cwd=src)
    ctx.run(["make", "install"], cwd=src)
    # `make install` only copies the binaries; install tempo.cfg + runtime data
    # into $PREFIX/tempo so $TEMPO points at a complete runtime tree.
    if ctx.dry_run:
        ctx.plan(f"install tempo runtime → {_pref(ctx, 'tempo')}: tempo.cfg (paths rewritten), "
                 "tempo.hlp, obsys.dat, clock/, ephem/, tzpar/")
    else:
        _install_tempo_runtime(ctx, src)


# ---------------------------------------------------------------------------
# tempo2
# ---------------------------------------------------------------------------
def build_tempo2(ctx) -> None:
    src = ctx.src_dir / "tempo2"
    ref = ctx.pinned_ref("tempo2")
    ctx.ensure_repo(src, ctx.versions["TEMPO2_URL"],
                    ctx.versions.get("TEMPO2_MIRROR_URL", ""), ref, "tempo2")
    resolved = ctx.resolve_repo_ref(src, ref)
    log_info(f"tempo2 @ {resolved}")
    if ctx.is_moving_ref(ref) and not ctx.dry_run:
        ctx.write_back_ref("TEMPO2_REF", resolved)

    # T2runtime (clock/ephemerides) goes in before bootstrap; --enable-shared builds libtempo2.so
    ctx.install_t2runtime(src)
    ctx.run_bootstrap(src)
    ctx.run(["./configure", f"--prefix={_pref(ctx, 'tempo2')}", "--enable-shared"], cwd=src)
    _check_pgplot_detected(ctx, src, "tempo2")
    ctx.run(["make", f"-j{ctx.jobs}"], cwd=src)
    ctx.run(["make", "install"], cwd=src)
    # tempo2 plotting plugins (plk, plotMany, grTemplate, ...) are compiled only
    # when configure detected PGPLOT.  Best-effort: a plugin failure does not
    # invalidate the installed core tempo2.
    if ctx.run(["make", "plugins"], cwd=src, ok=False):
        ctx.run(["make", "plugins-install"], cwd=src, ok=False)
    else:
        log_warn("tempo2: plugin build failed (non-fatal); core tempo2 is installed")


# ---------------------------------------------------------------------------
# pgplot — djerius/pgplot-autotool (autotools build, no tarball+patch)
# ---------------------------------------------------------------------------
def build_pgplot(ctx) -> None:
    if (ctx.prefix / "pgplot/grfont.dat").exists():
        log_ok(f"PGPLOT already present ({ctx.prefix}/pgplot), skipping")
        return
    src = ctx.src_dir / "pgplot-autotool"
    ref = ctx.versions.get("PGPLOT_REF") or "5.2.2-9"
    url = ctx.versions["PGPLOT_URL"]
    ctx.ensure_repo(src, url, "", ref, "pgplot (djerius/pgplot-autotool)")
    resolved = ctx.resolve_repo_ref(src, ref)
    log_info(f"pgplot @ {resolved}")
    if ctx.is_moving_ref(ref) and not ctx.dry_run:
        ctx.write_back_ref("PGPLOT_REF", resolved)
    # djerius/pgplot-autotool ships a bootstrap (autoreconf -fvi) + standard autotools build
    ctx.run_bootstrap(src)
    ctx.run(["./configure", f"--prefix={_pref(ctx, 'pgplot')}"], cwd=src)
    ctx.run(["make", f"-j{ctx.jobs}"], cwd=src)
    ctx.run(["make", "install"], cwd=src)


# ---------------------------------------------------------------------------
# psrchive
# ---------------------------------------------------------------------------
def build_psrchive(ctx) -> None:
    src = ctx.src_dir / "psrchive"
    ref = ctx.pinned_ref("psrchive")
    ctx.ensure_repo(src, ctx.versions["PSRCHIVE_URL"],
                    ctx.versions.get("PSRCHIVE_MIRROR_URL", ""), ref, "psrchive")
    resolved = ctx.resolve_repo_ref(src, ref)
    log_info(f"psrchive @ {resolved}")
    if ctx.is_moving_ref(ref) and not ctx.dry_run:
        ctx.write_back_ref("PSRCHIVE_REF", resolved)

    tempo2_bin = ctx.prefix / "tempo2/bin/tempo2"
    if not tempo2_bin.is_file() and not shutil.which("tempo2"):
        log_warn(f"psrchive: {tempo2_bin} not found; configure may disable tempo2-dependent features")

    ctx.run_bootstrap(src)
    ctx.run(["./configure", f"--prefix={_pref(ctx, 'psrchive')}"], cwd=src)
    _check_pgplot_detected(ctx, src, "psrchive")
    ctx.run(["make", f"-j{ctx.jobs}"], cwd=src)
    ctx.run(["make", "install"], cwd=src)


# ---------------------------------------------------------------------------
# dspsr — needs psrchive's autoconf macros + API-compat patches (idempotent)
# ---------------------------------------------------------------------------
def _git_grep_files(src: Path, pattern: str, *globs: str, regex: bool = False) -> list[Path]:
    cmd = ["git", "-C", str(src), "grep", "-l"]
    if regex:
        cmd += ["-E"]
    cmd += ["-e", pattern, "--", *globs]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return []
    return [src / p for p in r.stdout.splitlines() if p.strip()]


def _sub_files(files: list[Path], old: str, new: str) -> None:
    for f in files:
        data = f.read_text(encoding="utf-8")
        if old in data:
            f.write_text(data.replace(old, new), encoding="utf-8")


def patch_dspsr_for_psrchive(ctx, src: Path) -> None:
    # a) Signal::Basis / enum values / Conventional → Convention::*
    for old, new in [
        ("Signal::Basis", "Convention::Basis"),
        ("Signal::Conventional", "Convention::Conventional"),
    ]:
        files = _git_grep_files(src, old, "*.h", "*.C")
        if files:
            log_info(f"dspsr patch: {old} → {new}")
            _sub_files(files, old, new)
    for rx_old, rx_new in [(r"Signal::(Circular|Linear|Elliptical)", r"Convention::\1")]:
        files = _git_grep_files(src, rx_old, "*.h", "*.C", regex=True)
        if files:
            log_info("dspsr patch: Signal::{Circular,Linear,Elliptical} → Convention::*")
            for f in files:
                data = f.read_text(encoding="utf-8")
                new_data = re.sub(rx_old, rx_new, data)
                if new_data != data:
                    f.write_text(new_data, encoding="utf-8")

    # b) Calibration::Faraday was removed; equivalent is MEAL::Faraday
    if _git_grep_files(src, "Pulsar/Faraday.h", "*.h"):
        log_info("dspsr patch: Calibration::Faraday → MEAL::Faraday")
        derot_h = src / "Signal/General/dsp/Derotation.h"
        if derot_h.exists():
            data = derot_h.read_text(encoding="utf-8")
            data = data.replace('#include "Pulsar/Faraday.h"', '#include "MEAL/Faraday.h"')
            data = data.replace("Calibration::Faraday birefringence;", "MEAL::Faraday birefringence;")
            derot_h.write_text(data, encoding="utf-8")
        derot_c = src / "Signal/General/Derotation.C"
        if derot_c.exists():
            data = derot_c.read_text(encoding="utf-8")
            data = data.replace("Calibration::Faraday temp;", "MEAL::Faraday temp;")
            derot_c.write_text(data, encoding="utf-8")

    # c) Signal::string2Basis removed → stream via Convention::Basis
    ascii_obs = src / "Kernel/Classes/ASCIIObservation.C"
    if ascii_obs.exists():
        data = ascii_obs.read_text(encoding="utf-8")
        old = "    set_basis( Signal::string2Basis(buffer) );"
        if old in data:
            log_info("dspsr patch: string2Basis → istringstream")
            new = (
                "    // psrchive >= 2026-05-01 removed Signal::string2Basis; stream via Convention::Basis\n"
                "    std::istringstream basis_input (buffer);\n"
                "    Convention::Basis basis;\n"
                "    basis_input >> basis;\n"
                "    set_basis( basis );"
            )
            data = data.replace(old, new)
            if "#include <sstream>" not in data:
                if "#include <algorithm>" in data:
                    data = data.replace("#include <algorithm>",
                                        "#include <algorithm>\n#include <sstream>", 1)
                else:
                    lines = data.splitlines(keepends=True)
                    idx = next((i for i, ln in enumerate(lines) if ln.startswith("#include")), 0)
                    lines.insert(idx, "#include <sstream>\n")
                    data = "".join(lines)
            ascii_obs.write_text(data, encoding="utf-8")

    # d) sigproc backend: MEAL namespace + new Mount/Directional API
    sig = src / "Kernel/Formats/sigproc/SigProcObservation.C"
    if sig.exists():
        data = sig.read_text(encoding="utf-8")
        if "\n  Horizon horizon;" in data:
            log_info("dspsr patch: sigproc MEAL namespaces + new Mount API")
            data = data.replace("\n  Horizon horizon;", "\n  MEAL::Horizon horizon;")
            data = data.replace("\n  Directional* directional = &horizon;",
                                "\n  MEAL::Directional* directional = &horizon;")
            old = (
                "    // configure the source coordinates\n"
                "    directional->set_source_coordinates( coordinates );\n"
                "\n"
                "    MJD mjd(tstart);\n"
                "    directional->set_epoch( mjd );"
            )
            new = (
                "    // configure the source coordinates\n"
                "    // psrchive >= 2026-05: Mount::set_source_coordinates takes two radians args\n"
                "    directional->set_source_coordinates( coordinates.ra().getRadians(),\n"
                "                                         coordinates.dec().getRadians() );\n"
                "\n"
                "    // psrchive >= 2026-05: Directional::set_epoch removed; set local sidereal time\n"
                "    MJD mjd(tstart);\n"
                "    directional->set_local_sidereal_time( mjd.LST( longitude.getDegrees() ) * M_PI / 12.0 );"
            )
            if old in data:
                data = data.replace(old, new)
            sig.write_text(data, encoding="utf-8")


def copy_psrchive_m4(ctx, src: Path) -> None:
    pb_m4 = ctx.src_dir / "psrchive/.build-commons/autoconf"
    if not pb_m4.is_dir():
        log_warn(f"{pb_m4} not found; if configure reports missing macros, check the psrchive tree")
        return
    cfg = src / "config"
    for m in PSRCHIVE_M4:
        if not (cfg / m).exists() and (pb_m4 / m).exists():
            log_info(f"adding missing macro: {m}")
            if not ctx.dry_run:
                cfg.mkdir(parents=True, exist_ok=True)
                shutil.copy2(pb_m4 / m, cfg / m)


def build_dspsr(ctx) -> None:
    src = ctx.src_dir / "dspsr"
    ref = ctx.pinned_ref("dspsr")
    ctx.ensure_repo(src, ctx.versions["DSPSR_URL"],
                    ctx.versions.get("DSPSR_MIRROR_URL", ""), ref, "dspsr")
    resolved = ctx.resolve_repo_ref(src, ref)
    log_info(f"dspsr @ {resolved}")
    if ctx.is_moving_ref(ref) and not ctx.dry_run:
        ctx.write_back_ref("DSPSR_REF", resolved)

    psr_tools = [ctx.prefix / "psrchive/bin/psrchive-config",
                 ctx.prefix / "psrchive/bin/psrchive_config",
                 ctx.prefix / "psrchive/bin/psrchive"]
    if not any(p.is_file() for p in psr_tools) and not shutil.which("psrchive-config") and not shutil.which("psrchive_config"):
        log_warn(f"dspsr: no psrchive tools found under {ctx.prefix}/psrchive/bin; "
                 "bootstrap/configure will most likely fail (install psrchive first)")

    ctx.select_dspsr_backends(src)
    patch_dspsr_for_psrchive(ctx, src)
    copy_psrchive_m4(ctx, src)

    ctx.run_bootstrap(src)
    # sigproc backend includes MEAL headers by flat name → add -I.../psrchive/include/MEAL
    meal_inc = f"-I{_pref(ctx, 'psrchive')}/include/MEAL"
    cppflags = ctx.build_env()["CPPFLAGS"] + " " + meal_inc
    cfg = ["./configure", f"--prefix={_pref(ctx, 'dspsr')}",
           "F77=gfortran", "CFLAGS=-fPIC", "FFLAGS=-fPIC"]
    if Path("/usr/local/cuda").is_dir():
        log_info("found /usr/local/cuda; enabling CUDA support (dspsr -cuda 0 ...)")
        cfg += ["--with-cuda-dir=/usr/local/cuda",
                "--with-cuda-include-dir=/usr/local/cuda/include",
                "--with-cuda-lib-dir=/usr/local/cuda/lib64"]
    ctx.run(cfg, cwd=src, env={"CPPFLAGS": cppflags})
    _check_pgplot_detected(ctx, src, "dspsr")
    ctx.run(["make", f"-j{ctx.jobs}"], cwd=src)
    ctx.run(["make", "install"], cwd=src)


# ---------------------------------------------------------------------------
# psrcat — ATNF download URL is dead, tarball fetched manually
# ---------------------------------------------------------------------------
def build_psrcat(ctx) -> None:
    bin_ = ctx.prefix / "psrcat/bin/psrcat"
    db = ctx.prefix / "psrcat/psrcat.db"
    if bin_.is_file() and db.is_file():
        log_ok("psrcat already installed, skipping")
        return
    root = ctx.src_dir / "psrcat_tar"

    pkg = None
    if ctx.psrcat_tarball:
        tb = Path(os.path.expanduser(ctx.psrcat_tarball))
        if tb.is_file():
            pkg = tb
        elif not ctx.dry_run:
            raise SystemExit(f"psrcat: --psrcat-tarball file does not exist: {ctx.psrcat_tarball}")
        else:
            ctx.plan(f"psrcat: --psrcat-tarball not found: {ctx.psrcat_tarball}")
    else:
        # local package supplied via --tarball-dir, or already cached under $PREFIX/src
        for d in [x for x in (getattr(ctx, "tarball_dir", None), ctx.src_dir) if x]:
            for cand in sorted(d.glob("psrcat_pkg*.tar.gz")):
                if cand.is_file():
                    pkg = cand
                    break
            if pkg is not None:
                break
    if pkg is None:
        url = (ctx.versions.get("PSRCAT_URL") or "").strip()
        dest = ctx.src_dir / "psrcat_pkg.tar.gz"
        if url and not ctx.offline:
            log_info(f"psrcat: fetching {url}")
            ctx.ensure_tarball(url, dest, ctx.versions.get("PSRCAT_SHA256", ""))
            pkg = dest
    if pkg is None:
        msg = (
            "psrcat: no source package. Pass --psrcat-tarball PATH or put psrcat_pkg*.tar.gz "
            "under --tarball-dir / --src-dir (online mode downloads PSRCAT_URL from versions.env "
            "automatically; offline mode cannot download)")
        if ctx.dry_run:
            # dry-run must still print the full plan: warn instead of aborting
            log_warn(msg)
            ctx.plan(f"psrcat: extract psrcat_pkg*.tar.gz → {root}; compile with gcc -fcommon; "
                     "install bin/psrcat + psrcat.db")
            return
        raise SystemExit(msg)
    log_info(f"psrcat source package: {pkg}")

    if ctx.dry_run:
        ctx.plan(f"extract {pkg} → {root}; compile with gcc -fcommon; install bin/psrcat + psrcat.db")
        return

    shutil.rmtree(root, ignore_errors=True)
    ctx.archive_install(pkg, root)
    # compile the .c files in parallel (gcc compiles multiple sources sequentially in one call)
    sources = sorted(root.glob("*.c"))
    def _compile(c: Path) -> Path:
        obj = c.with_suffix(".o")
        ctx.run(["gcc", "-fcommon", "-O2", "-c", str(c), "-o", str(obj)], cwd=root)
        return obj
    workers = max(1, min(ctx.jobs, len(sources)))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            objects = list(pool.map(_compile, sources))
    else:
        objects = [_compile(c) for c in sources]
    ctx.run(["gcc", "-O2", "-o", "psrcat", *[str(o) for o in objects], "-lm"], cwd=root)
    bin_.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(root / "psrcat", bin_)
    os.chmod(bin_, 0o755)
    db_src = next((p for p in sorted(root.rglob("psrcat.db"))), None)
    if db_src is None:
        raise SystemExit(f"psrcat: no psrcat.db in the source package (check {root})")
    db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(db_src, db)
    os.chmod(db, 0o644)


# ---------------------------------------------------------------------------
# presto (optional, --with-presto)
# ---------------------------------------------------------------------------
def build_presto(ctx) -> None:
    src = ctx.src_dir / "presto"
    tag = ctx.pinned_ref("presto")
    ctx.ensure_repo(src, ctx.versions["PRESTO_URL"], "", tag, "presto")

    # meson is installed into the selected Python environment (keeps the system clean)
    ctx.venv_pip(["meson"])
    meson_bin = str(ctx.python_exe().parent / "meson")
    if not Path(meson_bin).exists():
        meson_bin = str(ctx.prefix / "venv/bin/meson")
    if not Path(meson_bin).exists():
        meson_bin = shutil.which("meson") or "meson"

    # `--wipe` lets a retry after a failed compile/install reuse the build dir
    setup_cmd = [meson_bin, "setup"]
    if (src / "build/meson-private").is_dir():
        setup_cmd.append("--wipe")
    setup_cmd += ["build", f"--prefix={_pref(ctx, 'presto')}"]
    if not ctx.run(setup_cmd, cwd=src, ok=False):
        log_warn("presto: meson setup failed (the most common cause is an upstream build that hard-requires PGPLOT)")
        log_warn("        skipping PRESTO; tempo2/psrchive/dspsr/psrcat are unaffected.")
        raise StageFailure("presto meson setup failed")
    ctx.run([meson_bin, "compile", "-C", "build", "-j", str(ctx.jobs)], cwd=src)
    ctx.run([meson_bin, "install", "-C", "build"], cwd=src)
    # Python bindings (non-fatal)
    try:
        ctx.venv_pip([str(src / "python")])
    except StageFailure:
        log_warn(f"presto: Python bindings install failed (non-fatal); the C tools are in {ctx.prefix}/presto/bin")
