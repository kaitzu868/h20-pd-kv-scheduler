"""Use the same flat imports in a source checkout and a deployment archive."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# Kits already contain the flat layout. In a checkout keep test side effects isolated.
if (Path(__file__).resolve().parents[1] / "scripts/stage.py").is_file():
    from scripts.stage import stage

    _workspace = TemporaryDirectory(prefix="h20-suite-")
    _lab = stage(Path(_workspace.name) / "lab", minimal=True)
    sys.path.insert(0, str(_lab))
