"""Radarhound: a learning code reviewer (B1a core)."""

import os

__version__ = "0.1.23"

if os.name == "nt":
    # Windows looks for a program in the current folder before PATH, and rh
    # runs in the checkout under review: a git.exe or claude.cmd committed
    # there would run. With this variable set, that folder is not searched.
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")
