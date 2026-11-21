"""Clean module entrypoint for `python3 -m fleet` without runpy pre-import warnings."""

from __future__ import annotations

from fleet.daemon import main

if __name__ == "__main__":
    main()
