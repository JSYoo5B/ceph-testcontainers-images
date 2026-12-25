"""Build one extension helper image from its directory here."""
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
NAMES = tuple(sorted(path.parent.name for path in HERE.glob("*/Dockerfile")))


def build(extension, platform, name=None, execute=subprocess.run):
    name = name or "ceph-testcontainers:extension-" + extension
    execute(["docker", "buildx", "build", "--load", "--platform", platform, "--provenance=false",
             "-t", name, str(HERE / extension)], check=True)
    return name
