"""CLI entrypoint for `python3 -m sessions.storage`."""
import sys

from sessions.storage.cli import _cli_main

if __name__ == "__main__":
    _rc = _cli_main(sys.argv[1:])
    sys.exit(0 if _rc is None else _rc)
