"""Style a separate workflow copy through the optional desktop Visio backend."""
from pathlib import Path
import sys

# Source checkout and packaged skill both keep this entry alongside the other
# launchers. Installed skills place visio_core directly beside this file.
_source_scripts = Path(__file__).resolve().parents[2] / "visio-diagrams" / "scripts"
if _source_scripts.is_dir():
    sys.path.insert(0, str(_source_scripts))

from visio_core.native_style import main


if __name__ == "__main__":
    raise SystemExit(main())
