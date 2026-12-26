#!/usr/bin/env python3
"""One-shot source-build installer for the pulsar astronomy stack (per-package layout).

Usage:
    python3 install_pulsar_stack.py --help
    python3 install_pulsar_stack.py --dry-run
    python3 install_pulsar_stack.py [--prefix DIR] [--with-presto] ...

Standard library only. Versions / pins / URLs live in versions.env.
"""

import os
import sys

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from installer.engine import main

    main()
