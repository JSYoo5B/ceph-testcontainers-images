"""The functional tests of an extension helper, each against one Ceph release.

A test first pulls the release's target images. The catalogue lists the
releases that a helper supports, and a publication of the helper runs every
test on each of them (docs/EXTENSIONS.md). A published release that does not
list the helper yet can be tested; one that the helper cannot work on is
refused.
"""
import subprocess

from check import extension_check
from catalog import releases

TESTS = {name: spec["tests"] for name, spec in extension_check.EXTENSIONS.items() if spec["tests"]}


def candidates(helper):
    """The published releases that a helper can be tested on."""
    return [name for name in releases.published() if not releases.helper_unsupported(name, helper)]


def admit(helper, test, release):
    if helper not in TESTS:
        raise ValueError("Helper " + repr(helper) + " has no functional test; choose one of " + ", ".join(TESTS))
    if test not in TESTS[helper]:
        raise ValueError("Unknown " + helper + " test " + repr(test) + "; choose one of " + ", ".join(TESTS[helper]))
    if release not in candidates(helper):
        reason = releases.helper_unsupported(release, helper) if release in releases.RELEASES else None
        raise ValueError("The " + helper + " helper cannot be tested on " + repr(release)
                         + (": " + reason.rstrip(".") if reason else "") + "; choose one of " + ", ".join(candidates(helper)))


def run(helper, test, image, platform, release=releases.DEFAULT, output=None,
        execute=subprocess.run, checker=extension_check.check):
    admit(helper, test, release)
    targets = releases.helper_targets(helper, release)
    for target in targets:
        execute(["docker", "pull", "--quiet", "--platform", platform, target], check=True)
    return checker(helper, image, platform, test, targets, output)
