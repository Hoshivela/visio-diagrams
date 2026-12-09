"""Compatibility import for repository tooling."""
from visio_core.vsdx_writer import *
from visio_core.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
