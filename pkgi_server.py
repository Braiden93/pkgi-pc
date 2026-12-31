#!/usr/bin/env python3
"""Headless CLI entry point for pkgi-pc-server (zero Qt dependencies)."""

import sys

from pkgi_pc.server import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
