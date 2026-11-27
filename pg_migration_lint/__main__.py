"""Allow running `python -m pg_migration_lint` directly."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
