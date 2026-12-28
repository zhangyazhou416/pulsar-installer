# pulsar-installer

One-command, source-build installer for the pulsar astronomy software stack — per-package layout, pinned versions, resumable stages, and full offline support. Pure standard-library Python (3.10+), no third-party dependencies.

English | [简体中文](README.zh-CN.md)

## Highlights

- **Per-package layout**: `fftw`, `cfitsio`, `tempo`, `tempo2`, `pgplot`, `psrchive`, `dspsr`, `psrcat`, `presto` each install into `$PREFIX/<name>/`; `env.sh` / `env.fish` aggregate `bin`/`lib`/`pkgconfig` automatically.
- **Version pinning**: URLs, git pins and Python package versions live in `versions.env`. Each run writes `$PREFIX/share/pulsar-stack/stack.lock` (SBOM: URL, pin, resolved SHA per git component + self-check results) and `selfcheck.json`.
- **Resumable**: every successful stage leaves a marker `$PREFIX/.stack/<stage>.done` (spec hash + resolved ref). Re-running skips stages whose inputs are unchanged. Existing checkouts are refreshed *before* the marker check, so moving refs (`HEAD`/`main`/`master`) and new pins are picked up.
- **Reproducible**: `--pin-*` overrides a single pin; moving refs are resolved once and written back to `versions.env` (online mode only).
- **Offline install**: pre-download repositories and tarballs once, then `--offline` builds with zero network access — made for environments where GitHub/GitLab is unreliable.
- **Automatic shell environment**: adds an idempotent hook to `~/.zshrc`, `~/.bashrc` or fish `config.fish` so the stack is available in every new shell — no manual edits needed.

## Components

| Software | Subdir | Source | Optional |
|---|---|---|---|
| fftw (single precision) | `fftw` | tarball (`FFTW_URL`, 3.2.2) | |
| cfitsio (reentrant) | `cfitsio` | tarball (`CFITSIO_URL`, 3.49) | |
| tempo | `tempo` | git | ✓ (failure only warns; runtime data + `tempo.cfg` installed into `$PREFIX/tempo` = `$TEMPO`) |
| tempo2 | `tempo2` | git `ipta/tempo2` (commit pinned) | |
| pgplot | `pgplot` | git `djerius/pgplot-autotool` (tag pinned) | ✓ (failure only warns) |
| psrchive | `psrchive` | git `gitlab.com/pulsar-astronomy/psrchive` (commit pinned; PGPLOT graphics when pgplot is installed) | |
| dspsr | `dspsr` | git `gitlab.com/pulsar-astronomy/dspsr` (commit pinned; PGPLOT tools/plotting when pgplot is installed) | |
| psrcat | `psrcat` | ATNF tarball (`PSRCAT_URL`, v2.6.1) | |
| presto | `presto` | git `scottransom/presto` (tag pinned) | ✓ (`--with-presto`) |

## Requirements

- Linux, with automatic package-manager detection: Debian/Ubuntu/Deepin (apt-get), Fedora/RHEL/Rocky/Alma (dnf/yum), Arch/Manjaro (pacman), openSUSE (zypper). Developed and verified on Deepin 25 / gcc 12; the other managers install the same dependency set but are less battle-tested.
- Python 3.10+ to run the installer itself.
- System build dependencies (equivalent packages, installed by the `apt-deps` stage):

  | Package manager | Distros | Command |
  |---|---|---|
  | `apt-get` | Debian/Ubuntu/Deepin | `apt-get update && apt-get install -y build-essential gfortran ...` |
  | `dnf` / `yum` | Fedora/RHEL/Rocky/Alma | `dnf install -y gcc gcc-c++ make gcc-gfortran ...` |
  | `pacman` | Arch/Manjaro | `pacman -Sy --needed --noconfirm gcc make gcc-fortran ...` |
  | `zypper` | openSUSE | `zypper --non-interactive install gcc gcc-c++ make gcc-fortran ...` |

  Online mode installs them for you (asks for confirmation unless `--yes`). On RHEL/CentOS, `autoconf-archive` may need the EPEL repository. Offline mode skips `apt-deps` — install them beforehand.
- ~20 GB free disk space in the prefix filesystem (checked in `preflight`).

## Quick start (online)

```bash
python3 install_pulsar_stack.py --dry-run   # print the full plan; no dirs, no apt, no network, no writes
python3 install_pulsar_stack.py --yes       # install into ~/Pulsar
python3 install_pulsar_stack.py --yes --with-presto          # also build presto
python3 install_pulsar_stack.py --yes --prefix /opt/pulsar   # custom install path
```

When it finishes, the installer has already appended an auto-source hook to your shell rc file (`~/.zshrc`, `~/.bashrc` or `~/.config/fish/config.fish`) and prints a reminder:

```text
>>>> REMINDER: activate the environment in your CURRENT shell
    source $HOME/.zshrc    # hook was added to /home/you/.zshrc
    # or open a new terminal; or directly: source /home/you/Pulsar/env.sh
```

Run that `source` command (or open a new terminal) and you are ready to use `tempo2`, `psrchive`, `dspsr`, `psrcat`, ...

## Offline install

Best for networks where GitHub/GitLab is slow or blocked. Prepare everything once on a machine with network, then install with `--offline`.

```bash
# 1. Prepare (once, with network):
#    - git clone the repositories into one directory:
#        tempo2 psrchive dspsr pgplot-autotool tempo [presto]
#      subdir names must match the repo names (also accepts <name>.git or bare repos).
#      For repos with submodules (psrchive, dspsr), check them out too:
#        git -C psrchive submodule update --init --recursive
#        git -C dspsr    submodule update --init --recursive
#    - download tarballs: fftw-3.2.2.tar.gz, cfitsio-3.49.tar.gz, psrcat_pkg*.tar.gz
#    - optional for pip: pip download -d wheels <packages pinned in versions.env PY_*>

# 2. Install offline (build deps must already be installed; apt-deps is skipped)
python3 install_pulsar_stack.py --offline --yes \
    --local-repos ~/pulsar-sources \
    --tarball-dir ~/pulsar-tarballs \
    --wheel-dir ~/wheels          # optional
```

Offline-mode behavior:

- **git**: local `git clone` from `--local-repos` (falling back to `--src-dir`) into `$PREFIX/src/<name>`. No fetch/clone network access. Submodule content (e.g. psrchive/dspsr `.build-commons`, `Util/meal`, `Util/epsic` and their nested `.build-commons`) is copied from the pre-downloaded checkouts; missing submodules raise a clear error before build.
- **pins**: if a `versions.env` pin exists in the local repo it is checked out (`checkout -f`); otherwise a warning is printed and the local HEAD is used. `stack.lock` records the actual resolved SHA. Offline mode never writes back to `versions.env`.
- **tarballs**: looked up in `--tarball-dir` → `--src-dir` → `~/Downloads` → cwd and copied to `$PREFIX/src`; checked against `*_SHA256` when configured and validated as gzip/tar; missing or corrupt → clear error.
- **Python packages**: with `--wheel-dir`, pip/uv is forced to `--no-index --find-links`; otherwise pip may rely on local caches (or an interpreter that already has the pinned versions installed, via `--python-env`).
- **apt-deps**: skipped automatically.

## Install layout

```text
$PREFIX/                          # default ~/Pulsar (--prefix DIR)
├── env.sh                        # POSIX shell env (bash/zsh)
├── env.fish                      # fish env
├── venv/                         # Python env (only with --python-env venv, the default)
├── share/pulsar-stack/           # stack.lock, selfcheck.json, build-info.txt
├── logs/                         # per-stage build logs <timestamp>_<stage>.log
├── .stack/                       # <stage>.done markers, <optional>.skipped notes
├── src/                          # downloaded tarballs + unpacked / cloned sources
├── fftw/  cfitsio/  pgplot/  tempo/  tempo2/
└── psrchive/  dspsr/  psrcat/  presto/
```

## Pipeline (stage order)

```text
preflight → apt-deps → python-venv → deps(fftw+cfitsio) → [tempo] → [pgplot] → tempo2
         → psrchive → dspsr → psrcat → [presto] → self-check
```

| Stage | What it does |
|---|---|
| `preflight` | toolchain check, disk space check (≥20 GB), create dirs, write `build-info.txt` |
| `apt-deps` | install system build deps using the detected package manager (apt-get/dnf/yum/pacman/zypper); online only, skipped in offline mode |
| `python-venv` | set up the Python environment (`venv`/`system`/path) and install pinned `PY_*` packages |
| `deps` | build fftw (float) and cfitsio (reentrant) from source |
| `tempo` | optional classic tempo; installs `clock/`, `ephem/`, `tzpar/`, `obsys.dat`, `tempo.hlp` and a `tempo.cfg` (paths rewritten to `$PREFIX/tempo`) into `$PREFIX/tempo` so `$TEMPO` is a complete runtime tree |
| `tempo2` | T2runtime (clocks/ephemerides) + tempo2 with `--enable-shared`; builds/installs the PGPLOT plugins (plk, plotMany, grTemplate, ...) when PGPLOT is detected |
| `pgplot` | optional PGPLOT (djerius/pgplot-autotool); must run before tempo2/psrchive/dspsr so their configure detects it |
| `psrchive` | psrchive (submodules initialized automatically online); builds psrplot/pav/... when PGPLOT is detected |
| `dspsr` | backends selection, psrchive ≥ 2026-05 API-compat patches (idempotent), optional CUDA; builds searchplot/plotting when PGPLOT is detected |
| `psrcat` | compile 12 C sources in parallel with `gcc -fcommon`, install `psrcat` + `psrcat.db` |
| `presto` | optional PRESTO via meson (`--with-presto`) |
| `self-check` | version probes, write `selfcheck.json`, `stack.lock`, `env.sh`/`env.fish` and shell hook |

Optional stages (`tempo`, `pgplot`, `presto`) never abort the run on failure; they write `$PREFIX/.stack/<stage>.skipped` and the summary shows `FAIL*`. A stale `.skipped` is removed when the stage later succeeds.

## Shell and Python environments

**Shell environment.** At the end of a run the installer:

1. writes `$PREFIX/env.sh` (POSIX syntax) and `$PREFIX/env.fish` (fish syntax);
2. appends an idempotent marked block to the rc file selected from `$SHELL`:
   zsh → `~/.zshrc`, bash → `~/.bashrc`, fish → `~/.config/fish/config.fish` (`$XDG_CONFIG_HOME` respected);
   if `$SHELL` is unknown it falls back to whichever rc exists;
3. prints a reminder to `source` that rc file (or open a new terminal) for the current shell.

Re-running with a different `--prefix` replaces the block in place. Use `--no-shell-rc` to skip the rc edit entirely (then `source $PREFIX/env.sh` manually). The block looks like:

```sh
# >>> pulsar-stack (install_pulsar_stack.py) >>>
if [ -f "$HOME/Pulsar/env.sh" ]; then source "$HOME/Pulsar/env.sh"; fi
# <<< pulsar-stack (install_pulsar_stack.py) <<<
```

**Python environment** (`--python-env`):

| Mode | Behavior |
|---|---|
| `venv` (default) | creates `$PREFIX/venv`; prefers `uv venv --python 3.12`, else `python3 -m venv` (Debian/Deepin need `python3.X-venv`, e.g. `apt install python3.12-venv`; `apt-deps` installs `python3-venv`) |
| `system` | uses the default `python3` on `PATH` (e.g. a conda base env) and pip-installs the pinned deps into it |
| `/path/to/python` or `/path/to/env` | uses that interpreter, a conda env prefix (with `bin/python`), or an existing venv prefix |

Switching `--python-env` changes the stage spec, so `python-venv` re-runs automatically. `env.sh`/`env.fish` export `PULSAR_PYTHON` pointing at the chosen interpreter.

## Options

| Option | Description |
|---|---|
| `--prefix DIR` | Install prefix (default `~/Pulsar`; env fallback `PULSAR_PREFIX` > `PSRSOFT_DIR`) |
| `--jobs N` | Parallel build jobs (default `nproc`) |
| `--with-presto` | Also build the optional `presto` stage |
| `--without STAGE` | Skip a stage (repeatable) |
| `--only STAGES` | Run only these stages (comma-separated and/or repeatable, e.g. `tempo2,psrchive`; `--only presto` enables presto) |
| `--pin-tempo2/psrchive/dspsr/presto REF` | Override one component pin (commit/tag/branch) |
| `--psrcat-tarball PATH` | Local psrcat source package (optional; offline mode needs it or `psrcat_pkg*.tar.gz` under `--tarball-dir`) |
| `--src-dir DIR` | Source/download directory (default `$PREFIX/src`) |
| `--env-file FILE` | Path of the generated shell env file (default `$PREFIX/env.sh`) |
| `--offline` | Offline mode: no network, no apt, no fetch |
| `--local-repos DIR` | Offline: directory of pre-cloned git repos (also searched: `--src-dir`) |
| `--tarball-dir DIR` | Directory of source tarballs (`fftw-*.tar.gz`, `cfitsio-*.tar.gz`, `psrcat_pkg*.tar.gz`) |
| `--wheel-dir DIR` | Local Python wheels (pip/uv `--no-index --find-links`) |
| `--python-env MODE` | `venv` (default), `system`, or a path to a python executable / conda env / venv prefix |
| `--no-shell-rc` | Do not touch `~/.zshrc` / `~/.bashrc` / fish `config.fish` |
| `--dry-run` | Print the full plan with zero side effects |
| `--yes` / `-y` | Skip the apt confirmation (required in non-interactive environments) |
| `--no-color` | Disable colored output |

## Reproducibility and resume

- **Pins** live in `versions.env`; change them there or override one at a time with `--pin-*`.
- **Markers**: `$PREFIX/.stack/<stage>.done` stores `spec=<sha256 of stage inputs>`, `ref=<resolved git SHA>` and a timestamp. A stage is skipped only when both match. Re-run the same command to resume after a failure.
- **Freshness**: before the marker check the installer fetches existing git checkouts and updates moving refs, so `HEAD`/`main`/`master` pins pick up new upstream commits; a changed pin in `versions.env` also invalidates the marker.
- **Lockfile**: `$PREFIX/share/pulsar-stack/stack.lock` records generator, prefix, `offline` flag, per-component URL/pin/resolved SHA (or version) and self-check status.
- **Self-check** re-runs whenever any upstream stage marker changed, and probes `tempo2`, `tempo` (binary + `$TEMPO/tempo.cfg` with existing `CLKDIR`/`EPHDIR`/`PARDIR`/`OBSYS` paths), `psrchive`, `dspsr`, `psrcat`, `pgplot` (library + `grfont.dat`) and its tool probes (`psrchive/bin/psrplot`, `dspsr/bin/searchplot`, tempo2 `plotMany_*.t2`), `astropy/pint` in the chosen Python and optional `presto`.

## Notes and troubleshooting

- **Downloads**: `ensure_tarball`/`download_with_retry` retry 3 times with 2/5/10 s backoff, compare `Content-Length`, validate `.tar.gz` streams (catches truncated downloads), and verify `*_SHA256` when set (`FFTW_SHA256`, `CFITSIO_SHA256`, `PSRCAT_SHA256` in `versions.env`). A corrupt cached tarball is deleted and re-downloaded online.
- **Submodules**: psrchive and dspsr use git submodules (`Util/meal`, `Util/epsic`, `.build-commons`, plus nested `.build-commons`). Online, `git submodule update --init --recursive` runs automatically; offline, the installer copies them from the pre-downloaded checkout and errors if content is missing.
- **psrcat**: downloaded automatically from `PSRCAT_URL` to `$PREFIX/src/psrcat_pkg.tar.gz`; offline mode needs a local package via `--psrcat-tarball` or `--tarball-dir`.
- **uv / ensurepip**: on Debian/Deepin `python3 -m venv` requires the matching `python3.X-venv` package; installing `uv` avoids this (it creates venvs itself). The installer prints a clear hint when `ensurepip` is missing.
- **Why source-build fftw/cfitsio**: the distro `libfftw3-dev` setup here lacks the single-precision/reentrant dev support needed by psrchive/dspsr, so both are built into the prefix.
- **tempo runtime**: upstream `make install` only installs the `tempo`/`print_resid` binaries and its configure-generated `tempo.cfg` embeds source-tree (`@abs_top_srcdir@`) paths. The installer therefore copies `clock/`, `ephem/`, `tzpar/`, `obsys.dat` and `tempo.hlp` into `$PREFIX/tempo` and writes `$PREFIX/tempo/tempo.cfg` with `CLKDIR`/`PARDIR`/`EPHDIR`/`OBSYS` pointing at that prefix (matching the runtime layout `export TEMPO=<prefix>/tempo`), so `tempo` works independently of `$PREFIX/src`.
- **dspsr specifics**: writes `backends.list` (28 backends), copies missing autoconf macros from psrchive's `.build-commons/autoconf` (including `x11.m4`, which `pgplot.m4` requires), applies idempotent API-compat patches for psrchive ≥ 2026-05, and enables CUDA automatically when `/usr/local/cuda` exists.
- **PGPLOT detection**: tempo2/psrchive/dspsr use the `SWIN_LIB_PGPLOT` macro, which probes `-I$PGPLOT_DIR` / `-L$PGPLOT_DIR`, while `djerius/pgplot-autotool` installs headers as `$PREFIX/pgplot/include/pgplot/cpgplot.h` and libs in `$PREFIX/pgplot/lib`. The installer therefore passes `-I$PREFIX/pgplot/include/pgplot` in `CPPFLAGS` and `-L$PREFIX/pgplot/lib` in `LDFLAGS`; if PGPLOT is present but configure still fails to detect it, the tempo2/psrchive/dspsr stage aborts instead of silently building without graphics. The stage marker includes `pgplot=0/1`, so re-running after a later pgplot install automatically reconfigures those three components.
- **conda pollution**: conda directories are stripped from `PATH` for build subprocesses so `configure` does not pick them up (the log notes what was stripped).
- **Git progress**: `git clone`/`git fetch` output streams live; progress updates render in place on a TTY and line-by-line when redirected/logged.
- **Logs**: each stage writes `$PREFIX/logs/<timestamp>_<stage>.log`; failures print the log path.
