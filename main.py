"""Thin shim so `python main.py ...` works as an alias for `python -m pytha_REST ...`."""

from pytha_REST.core.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
