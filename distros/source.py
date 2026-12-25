"""Build a local source image: a base OS version with one Ceph release installed.

Each base has its own directory here. The Ceph version and the platform are
the only inputs of its Dockerfile. A source image is never published.
"""
from pathlib import Path
import subprocess

from catalog import releases

HERE = Path(__file__).resolve().parent


def default_name(base, release):
    return "ceph-source:" + releases.tag_name(base) + "-" + release


def command(base, release, platform, name):
    bases = releases.BASES
    if base not in bases:
        raise ValueError("Unknown base " + repr(base) + "; choose one of " + ", ".join(bases)
                         + ". The official Ceph image already is a source image.")
    if release not in bases[base]:
        raise ValueError(base + " has no Ceph " + repr(release) + "; choose one of " + ", ".join(bases[base]))
    platforms = ["linux/" + architecture for architecture in bases[base][release]]
    if platform not in platforms:
        raise ValueError(base + " has Ceph " + release + " for " + ", ".join(platforms) + " only, not for " + platform)
    return ["docker", "buildx", "build", "--load", "--platform", platform, "--provenance=false",
            "--build-arg", "CEPH_RELEASE=" + release, "-t", name,
            "--file", str(HERE / base / "Dockerfile"), str(HERE)]


def build(base, release, platform, name=None, execute=subprocess.run):
    name = name or default_name(base, release)
    execute(command(base, release, platform, name), check=True)
    return name
