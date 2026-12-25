"""The checks of an extension helper: its requirement check, and its
functional tests, each against one Ceph release.

Both run check/extension_check.py on the helper with the options of that one
check; a functional test first pulls the release's target images. The
catalogue lists the releases that a helper supports, and a publication of the
helper runs every test on each of them (docs/EXTENSIONS.md). A published
release that does not list the helper yet can be tested; one that the helper
cannot work on is refused.
"""
import subprocess

from check import extension_check
from check import extension_netem
from catalog import releases

# Each helper's functional tests, with the checker options that select them.
TESTS = {
    "netem": {
        "delay": ("--functional", "--delay"),
        "selectors": ("--functional", *(word for name in extension_netem.SELECTORS for word in ("--selector", name))),
        "rate": ("--functional", "--rate"),
        "packet-faults": ("--functional", "--packet-faults")},
    "capture": {"traffic": ("--functional",)},
    # The clock helper never runs: its interposer is loaded in each target.
    "clock": {"load": ()},
}
# The requirement check, and the options that complete it.
CHECK = "check"
CHECK_OPTIONS = {"netem": ("--rate", "--packet-faults")}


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


def options(helper, test, release, platform, image, output=None):
    """The checker options of one check, and the targets it needs locally."""
    if test == CHECK:
        chosen, targets = CHECK_OPTIONS.get(helper, ()), []
    else:
        admit(helper, test, release)
        chosen, targets = TESTS[helper][test], releases.helper_targets(helper, release)
    return ["--extension", helper, "--image", image, "--platform", platform, *chosen,
            *(word for target in targets for word in ("--target", target)),
            *(["--output-dir", str(output)] if output else [])], targets


def run(helper, test, image, platform, release=releases.DEFAULT, output=None,
        execute=subprocess.run, checker=extension_check.main):
    chosen, targets = options(helper, test, release, platform, image, output)
    for target in targets:
        execute(["docker", "pull", "--quiet", "--platform", platform, target], check=True)
    return checker(chosen)
