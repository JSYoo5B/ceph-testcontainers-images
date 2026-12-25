"""Build a source image from the user's own .deb or .rpm packages of Ceph."""
from pathlib import Path
import subprocess

from catalog import releases
from distros import own
from roles import extract


def deb_bases():
    return [base for base in releases.BASES if " AS own-packages\n" in (own.HERE / base / "Dockerfile").read_text()]


def build(base, directory, platform, name=None, execute=subprocess.run, describe=extract.describe_source):
    """base is a directory here for .deb files, or an official Ceph image for
    .rpm files."""
    directory = Path(directory).resolve()
    if base in deb_bases():
        suffix, dockerfile, tag, arguments = ".deb", base + "/Dockerfile", releases.tag_name(base), {}
    elif base in releases.BASES or ("/" not in base and ":" not in base):
        raise own.Refused("Packages can be installed on " + ", ".join(deb_bases())
                          + " (.deb) or on an official Ceph image (.rpm), not on " + repr(base))
    else:
        suffix, dockerfile, tag, arguments = ".rpm", "own-rpms.Dockerfile", "official", {"SOURCE": base}
    if not directory.is_dir() or not any(path.suffix == suffix for path in directory.iterdir()):
        raise own.Refused(str(directory) + " has no " + suffix + " files, which " + base + " needs")
    if suffix == ".rpm" and describe(base, platform)["backend"] != "rpm":
        raise own.Refused(base + " is not an official Ceph image: its packages are not .rpm")
    return own.build(dockerfile, "own-packages", platform, {"packages": directory}, arguments, tag, name, execute)
