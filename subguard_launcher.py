"""PyInstaller and double-click friendly entrypoint for SubGuard."""

from __future__ import annotations

import sys

from subguard.cli import main


def _entrypoint() -> int:
    argv = sys.argv[1:] if len(sys.argv) > 1 else ["web"]
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(_entrypoint())
