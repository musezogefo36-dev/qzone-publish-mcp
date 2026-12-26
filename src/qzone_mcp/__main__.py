"""Allow python -m qzone_mcp to run the installable CLI."""

from __future__ import annotations

from .cli import main


if __name__ == "__main__":
    raise SystemExit(main())
