"""CLI entrypoint for `python3 -m fleet.notify`."""
from fleet.notify.dispatch import main

if __name__ == "__main__":
    raise SystemExit(main())
