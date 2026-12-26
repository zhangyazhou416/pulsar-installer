"""pulsar-stack installer — one-shot, source-build, per-package install.

Standard library only (argparse, subprocess, pathlib, json, urllib, tarfile).

Layout (per-package, each component under its own subdir of PREFIX):

    PREFIX/
      env.sh            # source once to configure PATH/LD_LIBRARY_PATH/...
      venv/             # Python environment
      .stack/  logs/  src/
      fftw/  cfitsio/  pgplot/  tempo/  tempo2/  psrchive/  dspsr/  psrcat/  presto/
"""

__version__ = "2.0.0"
