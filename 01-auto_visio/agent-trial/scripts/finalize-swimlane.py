"""Register and verify native swimlanes in one private desktop Visio session."""
from pathlib import Path
import sys

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
source_scripts = here.parents[1] / "visio-diagrams" / "scripts"
if source_scripts.is_dir():
    sys.path.insert(0, str(source_scripts))

from visio_core.native_swimlane import main

if __name__ == "__main__":
    raise SystemExit(main())
