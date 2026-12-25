"""The scripts that run inside a source image import each other by plain name,
as they do there."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
