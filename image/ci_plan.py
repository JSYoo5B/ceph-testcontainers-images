#!/usr/bin/env python3
"""Select the CI steps of a change, of a requested check or of a publication.

  python3 image/ci_plan.py changed --base HEAD^1
  python3 image/ci_plan.py request "/ci run netem packet-faults on 18.2.0"
  python3 image/ci_plan.py publication --helper netem
  python3 image/ci_plan.py publication --release 20.2.6

Each prints the selected steps as JSON lists: units (host unit tests),
helpers (one helper build and requirement check, with its functional tests)
and roles (one role build and requirement check, with its functional
scenarios). Every functional test and scenario is one job on one release. The
workflows run exactly these lists (docs/CI_ACCESS.md lists the steps and the
request commands).
"""
import argparse
from fnmatch import fnmatchcase
import json
from pathlib import Path
import subprocess
import sys

import extension_check
import extension_test
import releases
import scenario

HELPERS = tuple(extension_check.EXTENSIONS)
SCENARIOS = tuple(scenario.suite.SCENARIOS)
# The areas of the host unit tests, each `make <area>-test`, and the Python
# versions that run it: the checkers support 3.9, and the MGR module checker
# runs under the interpreter of the image it checks.
UNITS = {"checker": ("3.9", "3.12"), "roles": ("3.9",), "extension": ("3.9",), "publication": ("3.9",)}
ALL = "*"
# What a changed path starts, first match only: unit areas, helpers, and role
# bases on the default release. An unlisted path starts every unit area.
RULES = (
    # Shared inputs of every helper build or check, and of the role checks.
    ("image/extension_check.py", ("extension", "publication"), ALL, ()),
    ("image/extension_test.py", ("extension", "publication"), ALL, ()),
    ("image/extension_runtime.py", ("extension",), ALL, ()),
    ("image/check.py", ALL, ALL, ALL),
    ("image/check-runtime.sh", ("checker",), (), ALL),
    ("Makefile", ALL, ALL, ALL),
    (".github/workflows/helper-checks.yml", ("publication",), ALL, ()),
    (".github/workflows/role-checks.yml", ("publication",), (), ALL),
    (".github/workflows/*", ("publication",), (), ()),
    # Tests need no image.
    ("image/tests/*", ("checker",), (), ()),
    ("image/roles/tests/*", ("roles",), (), ()),
    ("image/functional/tests/*", ("checker",), (), ()),
    ("image/extensions/tests/*", ("extension",), (), ()),
    ("image/publication/tests/*", ("publication",), (), ()),
    # One helper's build, probe and checks.
    *(("image/extensions/" + name + "/*", ("extension",), (name,), ()) for name in HELPERS),
    *(("image/extension_" + name + ".py", ("extension",), (name,), ()) for name in ("netem", "clock")),
    ("image/*capture*.py", ("extension",), ("capture",), ()),
    # The role build and its requirement check.
    ("image/roles/*", ("checker", "roles"), (), ALL),
    ("image/mgr_modules.py", ("checker",), (), ALL),
    ("image/ci.py", ("publication",), (), ALL),
    ("image/debian/*", ("checker",), (), ("debian",)),
    ("image/ubuntu/*", ("checker",), (), ("ubuntu",)),
    ("image/alpine/*", ("checker",), (), ()),
    ("image/functional/*", ("checker",), (), ()),
    ("image/releases.py", ALL, (), ALL),
    # The catalogue's data and the publication scripts build nothing.
    ("image/releases.json", ALL, (), ()),
    ("image/publish.py", ("extension", "publication"), (), ()),
    ("image/distribute.py", ("publication",), (), ()),
    ("image/authorize.py", ("publication",), (), ()),
    ("image/ci_command.py", ("publication",), (), ()),
    ("image/ci_plan.py", ("publication",), (), ()),
    ("image/scenario.py", ("publication",), (), ()),
)
# A documentation file needs no step in any directory.
DOCUMENTATION = ("*.md", "docs/*", "LICENSE", ".idea/*", ".github/ISSUE_TEMPLATE/*")


class Refused(ValueError):
    """A request that names no known step."""


def helper_cell(helper, architecture, tests=()):
    return {"helper": helper, "architecture": architecture, "runner": releases.RUNNERS[architecture],
            "tests": [{"test": test, "release": release} for test, release in tests]}


def role_cell(release, variant, architecture, scenarios=()):
    return {"release": release, "variant": variant, "architecture": architecture,
            "runner": releases.RUNNERS[architecture], "scenarios": list(scenarios)}


def steps(units=(), helpers=(), roles=()):
    return {"units": [{"area": area, "python": python} for area in UNITS if area in units for python in UNITS[area]],
            "helpers": list(helpers), "roles": list(roles)}


def changed(paths):
    """The automatic steps of a change: no functional test, and one release."""
    units, helpers, bases = set(), set(), set()
    for path in paths:
        if any(fnmatchcase(path, pattern) for pattern in DOCUMENTATION):
            continue
        rule = next((rule[1:] for rule in RULES if fnmatchcase(path, rule[0])), (ALL, (), ()))
        for chosen, names, every in zip((units, helpers, bases), rule, (UNITS, HELPERS, releases.VARIANTS)):
            chosen.update(every if names == ALL else names)
    return steps(units,
                 [helper_cell(helper, architecture) for helper in HELPERS if helper in helpers
                  for architecture in releases.ARCHITECTURES],
                 [role_cell(releases.DEFAULT, variant, architecture) for variant in releases.VARIANTS
                  if variant in bases for architecture in releases.ARCHITECTURES
                  if (variant, architecture) in releases.cohorts(releases.DEFAULT)])


def one_of(kind, value, choices):
    if value not in choices:
        raise Refused("Unknown " + kind + " " + repr(value) + "; choose one of " + ", ".join(choices))
    return value


def codenames():
    return tuple(dict.fromkeys(entry["codename"] for entry in releases.RELEASES.values()))


def chosen_releases(value, available, subject):
    """The releases that a request names, all of which the subject has. A
    codename or all selects those of its releases that the subject has."""
    if value == "all":
        chosen = list(available)
    elif value in codenames():
        chosen = [name for name in available if releases.release(name)["codename"] == value]
    else:
        chosen = [value] if value in available else []
    if not chosen:
        usable = {releases.release(name)["codename"] for name in available}
        names = [name for name in codenames() if name in usable]
        raise Refused(subject + " is not available on " + repr(value) + "; choose all, a codename ("
                      + ", ".join(names) + ") or one of " + ", ".join(available))
    return chosen


def request(command):
    """The steps that one /ci run command names, and nothing else."""
    words = command.split()
    if words[:2] != ["/ci", "run"] or len(words) < 3:
        raise Refused("Use /ci list, or /ci run <check> [on <release>] [<architecture>]")
    words = words[2:]
    architectures = releases.ARCHITECTURES
    if len(words) > 1 and words[-1] in architectures:
        architectures = (words.pop(),)
    narrowed = architectures != releases.ARCHITECTURES
    release = None
    if "on" in words:
        if words.index("on") != len(words) - 2:
            raise Refused("Name exactly one release, one codename or all after 'on', then at most an architecture")
        release = words[-1]
        words = words[:-2]
    if not words:
        raise Refused("Name a check before 'on'; see /ci list")
    name, narrow = words[0], words[1:]
    one_of("check", name, ("unit", *HELPERS, "roles", "scenario"))
    if len(narrow) > (2 if name == "scenario" else 1):
        raise Refused("Too many words after " + repr(name) + "; see /ci list")
    if name == "unit":
        if release or narrowed:
            raise Refused("The unit tests run on no release or architecture; use /ci run unit [<area>]")
        return steps([one_of("unit test area", narrow[0], tuple(UNITS))] if narrow else UNITS)
    if name in HELPERS:
        return helper_request(name, narrow[0] if narrow else None, release, architectures)
    if name == "scenario":
        if not narrow:
            raise Refused("Name a scenario; choose one of " + ", ".join(SCENARIOS))
        scenarios = (one_of("scenario", narrow.pop(0), SCENARIOS),)
    else:
        scenarios = ()
    base = one_of("base", narrow[0], releases.VARIANTS) if narrow else "official"
    available = [name for name in releases.names()
                 if any((base, architecture) in releases.cohorts(name) for architecture in architectures)]
    subject = "The " + base + " base" + (" for " + architectures[0] if narrowed else "")
    return steps(roles=[role_cell(name, base, architecture, scenarios)
                        for name in chosen_releases(release or releases.DEFAULT, available, subject)
                        for architecture in architectures if (base, architecture) in releases.cohorts(name)])


def helper_request(helper, test, release, architectures):
    tests = tuple(extension_test.TESTS.get(helper, ()))
    if test is not None:
        one_of(helper + " test", test, (extension_test.CHECK, *tests))
    if test == extension_test.CHECK or not tests:
        if release:
            raise Refused("The " + helper + " requirement check runs on no release"
                          + ("; name one of its tests: " + ", ".join(tests) if tests else ""))
        chosen = ()
    else:
        targets = chosen_releases(release or releases.DEFAULT, extension_test.candidates(helper),
                                  "The " + helper + " helper")
        chosen = [(name, target) for target in targets for name in ([test] if test else tests)]
    return steps(helpers=[helper_cell(helper, architecture, chosen) for architecture in architectures])


def helper_publication(helper):
    """One helper on both architectures, with its complete functional test on
    every release that lists it."""
    one_of("published helper", helper, extension_check.PUBLISHED)
    tests = [(test, release) for release in (releases.helper_releases(helper) if helper in extension_test.TESTS else ())
             for test in extension_test.TESTS[helper]]
    return steps(("extension",), [helper_cell(helper, architecture, tests) for architecture in releases.ARCHITECTURES])


def role_publication(release):
    """The bases of one release, official first, each with its cohorts."""
    releases.single(release)
    cells = [role_cell(release, variant, architecture) for variant in releases.VARIANTS
             for architecture in releases.ARCHITECTURES if (variant, architecture) in releases.cohorts(release)]
    return {"units": steps(("checker", "roles"))["units"],
            "bases": [{"variant": variant, "cohorts": [cell for cell in cells if cell["variant"] == variant]}
                      for variant in releases.VARIANTS if any(cell["variant"] == variant for cell in cells)]}


def listing():
    lines = ["/ci run <check> [on <release|codename|all>] [amd64|arm64]", "",
             "Without a release a check uses " + releases.DEFAULT + "; without an architecture it uses both.", "",
             "unit [" + "|".join(UNITS) + "]"]
    for helper in HELPERS:
        tests = extension_test.TESTS.get(helper)
        lines.append(helper + " [" + "|".join((extension_test.CHECK, *(tests or ()))) + "]"
                     + (" on " + ", ".join(extension_test.candidates(helper)) if tests else ""))
    lines += ["roles [" + "|".join(releases.VARIANTS) + "]", "scenario <name> [" + "|".join(releases.VARIANTS) + "]",
              "  names: " + ", ".join(SCENARIOS)]
    for variant in releases.VARIANTS:
        lines.append("  " + variant + " on " + ", ".join(
            name + ("" if len(arches) == len(releases.ARCHITECTURES) else " (" + arches[0] + " only)")
            for name in releases.names() for arches in [releases.release(name)[variant]["architectures"]] if arches))
    lines.append("codenames: " + ", ".join(codenames()))
    return "\n".join(lines)


def changed_paths(base):
    """Both names of a renamed file count as changed."""
    return subprocess.run(["git", "diff", "--no-renames", "--name-only", base, "HEAD"], check=True,
                          capture_output=True, text=True).stdout.splitlines()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    diff = commands.add_parser("changed", help="the automatic steps of the change from a base commit to HEAD")
    diff.add_argument("--base", required=True)
    comment = commands.add_parser("request", help="the steps of one /ci command")
    comment.add_argument("text", help="for example '/ci run clock on reef', or '/ci list'")
    publication = commands.add_parser("publication", help="the steps that qualify one publication")
    subject = publication.add_mutually_exclusive_group(required=True)
    subject.add_argument("--helper")
    subject.add_argument("--release")
    for command in (diff, comment, publication):
        command.add_argument("--github-output", type=Path)
    args = parser.parse_args(argv)
    if args.command == "request" and args.text.split() == ["/ci", "list"]:
        print(listing())
        plan = steps()
    else:
        if args.command == "changed":
            plan = changed(changed_paths(args.base))
        elif args.command == "request":
            plan = request(args.text)
        else:
            plan = helper_publication(args.helper) if args.helper else role_publication(args.release)
        print(json.dumps(plan, indent=2))
    if args.github_output:
        with args.github_output.open("a") as output:
            for name, value in plan.items():
                output.write(name + "=" + json.dumps(value, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
