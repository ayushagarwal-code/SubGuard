"""Allow running SubGuard via `python -m subguard`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
