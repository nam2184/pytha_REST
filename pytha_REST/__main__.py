"""Run the generator as a module: ``python -m pytha_REST openapi.json -o client.lua``."""
from pytha_REST.core.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
