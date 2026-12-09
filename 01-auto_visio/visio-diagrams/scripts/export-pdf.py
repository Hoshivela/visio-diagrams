"""Export a verified single-page drawing at its planned physical scale."""
from pathlib import Path
import sys

if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from visio_core.native_pdf import main

if __name__ == "__main__":
    raise SystemExit(main())
