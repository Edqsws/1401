#!/usr/bin/python3
"""Entry point for the privileged Linux helper (run directly as root, or through pkexec).

Kept as a script so pkexec does not need PYTHONPATH or a shell to start it.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from p1401 import linux_root  # noqa: E402

if __name__ == "__main__":
    sys.exit(linux_root.main(sys.argv[1:]))
