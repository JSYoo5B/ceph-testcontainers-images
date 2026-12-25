"""Build a local source image: a base OS version with one Ceph release installed.

Each base has its own directory here. The catalogue supplies the package
versions of a release. A source image is never published.
"""
from pathlib import Path
import subprocess

from catalog import releases

HERE = Path(__file__).resolve().parent


def default_name(base, release):
    return "ceph-source:" + base.replace("-", "") + "-" + release


def build_arguments(base, release):
    """The build arguments of a catalogued release; an experimental base
    fixes its own inputs."""
    if base in releases.EXPERIMENTAL:
        return {}
    distribution, = (name for name in releases.DISTRIBUTIONS if releases.base(release, name) == base)
    return releases.build_args(release, distribution)


def command(base, release, platform, name):
    prepared = releases.prepared()
    if base not in prepared:
        raise ValueError("Unknown base " + repr(base) + "; choose one of " + ", ".join(prepared)
                         + ". The official Ceph image already is a source image.")
    if release not in prepared[base]:
        raise ValueError(base + " has no Ceph " + repr(release) + "; choose one of " + ", ".join(prepared[base]))
    platforms = ["linux/" + architecture for architecture in prepared[base][release]]
    if platform not in platforms:
        raise ValueError(base + " has Ceph " + release + " for " + ", ".join(platforms) + " only, not for " + platform)
    arguments = [word for key, value in build_arguments(base, release).items() if value
                 for word in ("--build-arg", key + "=" + value)]
    return ["docker", "buildx", "build", "--load", "--platform", platform, "--provenance=false", "--target", "all",
            *arguments, "-t", name, str(HERE / base)]


def build(base, release, platform, name=None, execute=subprocess.run):
    name = name or default_name(base, release)
    execute(command(base, release, platform, name), check=True)
    return name
