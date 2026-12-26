# pulsar-installer

One-shot source-build installer for the pulsar astronomy software stack (per-package layout + pinned versions). Pure standard-library Python, no third-party dependencies.

English | [简体中文](README.zh-CN.md)

## Features

- **Per-package layout**: `fftw`/`cfitsio`/`tempo2`/`psrchive`/`dspsr`/`pgplot`/`psrcat`/`presto` each install into `$PREFIX/<name>/`; `env.sh` aggregates `bin`/`lib`/`pkgconfig` automatically.
- **Version pinning**: URLs and pins live in `versions.env` (git commits/tags pinned). After each successful build, `$PREFIX/share/pulsar-stack/stack.lock` is written (SBOM: resolved SHA + self-check result per component).
- **Resumable**: each successful stage leaves a marker at `$PREFIX/.stack/<stage>.done` (spec hash + ref); inputs unchanged → skipped automatically. Existing checkouts are refreshed before the marker check, so moving refs (`HEAD`/`main`/`master`) and new pins are detected.
- **Reproducible**: `--pin-*` overrides a single pin; moving refs are resolved once and written back to `versions.env`.
- **Offline install**: with sources pre-downloaded locally (repos + tarballs), `--offline` builds without any network access — useful where GitHub/GitLab is unreliable.

## Installed software

| Software | Subdir | Source | Optional |
|---|---|---|---|
| fftw (single precision) | `fftw` | tarball | |
| cfitsio (reentrant) | `cfitsio` | tarball | |
| tempo | `tempo` | git | ✓ (failure only warns) |
| tempo2 | `tempo2` | git `ipta/tempo2` | |
| pgplot | `pgplot` | git `djerius/pgplot-autotool` | ✓ (failure only warns) |
| psrchive | `psrchive` | git `gitlab.com/pulsar-astronomy/psrchive` | |
| dspsr | `dspsr` | git `gitlab.com/pulsar-astronomy/dspsr` | |
| psrcat | `psrcat` | tarball from ATNF URL (`PSRCAT_URL`; local file takes precedence) | |
| presto | `presto` | git `scottransom/presto` | ✓ (`--with-presto`) |

## Quick start (online)

```bash
python3 install_pulsar_stack.py --dry-run      # show the full plan (no side effects: no dirs, no apt, no network)
python3 install_pulsar_stack.py --yes          # install into ~/Pulsar (default)
python3 install_pulsar_stack.py --yes --prefix /opt/pulsar   # install path is configurable (--prefix)
python3 install_pulsar_stack.py --with-presto  # also build presto
source ~/Pulsar/env.sh                         # optional: env.sh is auto-sourced via ~/.zshrc or ~/.bashrc
```

## Offline install

For environments where GitHub/GitLab is unstable: download repositories and tarballs once (on a machine with network), then install offline.

```bash
# 1. Prepare once, while you have network:
#    - git clone the repositories: tempo2 psrchive dspsr pgplot-autotool tempo [presto]
#      (put them under one directory, subdir names matching repo names; <name>.git or bare repos also work)
#    - download tarballs: fftw-3.2.2.tar.gz, cfitsio-3.49.tar.gz, psrcat_pkg*.tar.gz
#    - optional: pip download -d wheels astropy==... (see the PY_* pins in versions.env)

# 2. Install offline (system build deps must be pre-installed; apt-deps is skipped automatically)
#    --prefix is configurable (default ~/Pulsar); --wheel-dir is optional
python3 install_pulsar_stack.py --offline --yes \
    --prefix ~/Pulsar \
    --local-repos ~/pulsar-sources \
    --tarball-dir ~/pulsar-tarballs \
    --wheel-dir ~/wheels
```

Offline-mode behavior:

- **git**: local `git clone` from `--local-repos` (or `--src-dir`) into `$PREFIX/src/<name>`; no fetch/clone network operations. Submodule content (e.g. psrchive/dspsr `.build-commons`) is copied from the pre-downloaded checkouts.
- **pins**: if a `versions.env` pin exists in the local repo it is checked out (`checkout -f`); otherwise a warning is printed and the local HEAD is used, with the actual resolved SHA recorded in `stack.lock`. Offline mode never writes back to `versions.env`.
- **tarballs**: searched in `--tarball-dir` → `--src-dir` → `~/Downloads` → cwd and copied into `$PREFIX/src`; verified against `*_SHA256` when configured; missing → clear error.
- **Python packages**: with `--wheel-dir`, pip/uv are forced to `--no-index --find-links`; otherwise local caches may be needed.
- **apt-deps**: skipped automatically (install the build dependencies beforehand).

## Layout

```
$PREFIX/                      # default ~/Pulsar
├── env.sh                    # source once to configure PATH/LD_LIBRARY_PATH/...
├── venv/                     # Python environment
├── .stack/  logs/  src/
├── fftw/  cfitsio/  pgplot/  tempo/  tempo2/
└── psrchive/  dspsr/  psrcat/  presto/
```

## Stage order

```
preflight → apt-deps → python-venv → deps(fftw+cfitsio) → [tempo] → tempo2 → [pgplot]
         → psrchive → dspsr → psrcat → [presto] → self-check
```

## Options

| Option | Description |
|---|---|
| `--prefix DIR` | Install prefix (default `~/Pulsar`; precedence `PULSAR_PREFIX` > `PSRSOFT_DIR`) |
| `--jobs N` | Parallel build jobs (default `nproc`) |
| `--without STAGE` | Skip a stage (repeatable) |
| `--only STAGES` | Run only the given stages (comma-separated, e.g. `tempo2,psrchive`) |
| `--pin-tempo2/psrchive/dspsr/presto REF` | Override a component pin |
| `--psrcat-tarball PATH` | Path to the psrcat source package (optional; otherwise found locally or downloaded from `PSRCAT_URL`) |
| `--src-dir DIR` | Source directory (default `$PREFIX/src`) |
| `--offline` | Offline mode: no network, no apt, no fetch; install from local pre-downloaded dirs |
| `--local-repos DIR` | Offline: directory of pre-cloned git repos (`tempo2/`, `psrchive/`, `dspsr/`, `pgplot-autotool/`, `tempo/`, `presto/`) |
| `--tarball-dir DIR` | Directory of source tarballs (`fftw-*.tar.gz`, `cfitsio-*.tar.gz`, `psrcat_pkg*.tar.gz`) |
| `--wheel-dir DIR` | Local Python wheels directory (pip/uv `--no-index --find-links`) |
| `--python-env MODE` | Python environment for the pinned deps: `venv` (default, creates `$PREFIX/venv`), `system` (use `python3` on PATH), or a path to a python executable / conda env prefix / existing venv prefix |
| `--no-shell-rc` | Do not add the auto-source hook for `env.sh` / `env.fish` to the shell rc file |
| `--dry-run` | Print the full plan, zero side effects |
| `--yes` / `-y` | Skip the apt confirmation (required in non-interactive environments) |

## Notes

- By default the installer appends an idempotent block to the user's shell rc — `~/.zshrc` (zsh), `~/.bashrc` (bash), or `~/.config/fish/config.fish` (fish, `$XDG_CONFIG_HOME` respected) — chosen from `$SHELL` with a fallback to whichever rc exists. The block sources `$PREFIX/env.sh` (or `env.fish` for fish) on every new shell, so the stack is on `PATH` automatically. Both `env.sh` (POSIX syntax) and `env.fish` (fish syntax) are always generated. Re-running updates the block in place if `--prefix` changed; use `--no-shell-rc` to skip this.
- System `libfftw3-dev` is double-precision only and `libcfitsio-dev` is non-reentrant, so fftw/cfitsio are built from source into the prefix.
- dspsr automatically applies API-compat patches for psrchive ≥ 2026-05 (idempotent; skipped when the patterns are gone).
- CUDA support for dspsr is enabled automatically when `/usr/local/cuda` is present.
- `conda` directories are stripped from `PATH` to avoid polluting `configure`.
- Optional `FFTW_SHA256` / `CFITSIO_SHA256` in `versions.env` enable tarball integrity verification on download/copy.
- The `python-venv` stage installs the pinned Python deps (astropy, numpy, pint-pulsar, ...) into the environment chosen by `--python-env`:
  - `venv` (default): creates `$PREFIX/venv`, preferring `uv venv`, else `python3 -m venv` (on Debian/Deepin this requires the matching `python3.X-venv` package, e.g. `apt install python3.12-venv`; `apt-deps` installs `python3-venv` when online). The venv is added to `PATH` in `env.sh`.
  - `system`: uses the default `python3` on your `PATH` (e.g. a conda environment) and pip-installs the deps into it. `env.sh` exports `PULSAR_PYTHON` pointing at that interpreter.
  - `/path/to/python` or `/path/to/env`: uses that existing interpreter, conda env prefix (contains `bin/python`), or existing venv prefix.
  Switching `--python-env` changes the stage spec, so the `python-venv` stage re-runs automatically.
