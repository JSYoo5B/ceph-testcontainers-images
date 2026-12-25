"""Select the CI steps of a change, of a requested check or of a publication.

  python3 -m ci.steps changed --base HEAD^1
  python3 -m ci.steps request "/ci run netem packet-faults on 18.2.0"
  python3 -m ci.steps publication --helper netem
  python3 -m ci.steps publication --release 20.2.6

Each prints the selected steps as JSON lists: units (host unit tests),
helpers (one helper build and requirement check, with its functional tests)
and roles (one role build and requirement check, with its functional
scenarios). Every functional test and scenario is one job on one release. The
workflows run exactly these lists (docs/MAINTAINING.md lists the steps and the
request commands).
"""
import argparse
from fnmatch import fnmatchcase
import json
from pathlib import Path
import subprocess
import sys

from catalog import releases
from check import extension_check, extension_test
from check.functional import suite

HELPERS = tuple(extension_check.EXTENSIONS)
# The name of a helper's requirement check in a request, beside its tests.
CHECK = "check"
SCENARIOS = tuple(suite.SCENARIOS)
# The areas of the host unit tests, each a directory with its own tests, and
# the Python versions that run it: the checkers support 3.9, and the MGR
# module checker runs under the interpreter of the image it checks.
UNITS = {"catalog": ("3.9",), "check": ("3.9", "3.12"), "ci": ("3.9",), "distros": ("3.9",), "roles": ("3.9",)}
ALL = "*"
# The page that catalog/document.py writes. A test compares it with the data.
GENERATED = "docs/CATALOGUE.md"
# What a changed path starts, first match only: unit areas, helpers, and role
# bases. An unlisted path starts every unit area.
RULES = (
    (GENERATED, ("catalog",), (), ()),
    # Tests need no image.
    *((area + "/tests/*", (area,), (), ()) for area in UNITS),
    # The commands, which the checks of the images run.
    *(("bin/" + name, ("check",), (), ALL) for name in ("extract-roles", "check-role")),
    ("bin/build-source", ("check",), (), tuple(releases.BASES)),
    ("bin/*-extension", ("check",), ALL, ()),
    ("bin/*", ("check",), (), ()),
    # Shared inputs of every helper build or check, and of the role checks.
    ("check/extension_check.py", ("check", "ci"), ALL, ()),
    ("check/extension_test.py", ("check", "ci"), ALL, ()),
    ("check/extension_runtime.py", ("check",), ALL, ()),
    ("extensions/build.py", ("check",), ALL, ()),
    ("check/role_check.py", ALL, ALL, ALL),
    ("check/check-runtime.sh", ("check", "roles"), (), ALL),
    ("check/mgr_modules.py", ("check",), (), ALL),
    ("check/probe.py", ("check", "roles"), (), ALL),
    ("check/functional/*", ("check",), (), ()),
    (".github/workflows/helper-checks.yml", ("ci",), ALL, ()),
    (".github/workflows/role-checks.yml", ("ci",), (), ALL),
    (".github/workflows/*", ("ci",), (), ()),
    # One helper's build, probe and checks.
    *(("extensions/" + name + "/*", ("check",), (name,), ()) for name in HELPERS),
    *(("check/extension_" + name + ".py", ("check",), (name,), ()) for name in ("netem", "clock", "capture")),
    # The source images, the role extraction and its requirement check.
    ("roles/*", ("check", "roles"), (), ALL),
    *(("distros/" + base + "/*", ("distros",), (), (base,)) for base in releases.BASES),
    # The user's own Ceph, which no CI build uses.
    ("distros/own*", ("distros",), (), ()),
    ("distros/*", ("distros",), (), tuple(releases.BASES)),
    ("catalog/releases.py", ALL, (), ALL),
    ("catalog/document.py", ("catalog",), (), ()),
    # The catalogue's data and the publication scripts build nothing.
    ("catalog/*.json", ALL, (), ()),
    ("ci/cohort.py", ("ci",), (), ALL),
    ("ci/publish.py", ("ci",), (), ()),
    ("ci/*", ("ci",), (), ()),
)
# A documentation file needs no step in any directory, except the generated page.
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


def default_bases():
    return [variant for variant in releases.VARIANTS if releases.architectures(releases.DEFAULT, variant)]


def base_cells(base):
    """The cohorts of one release on a base."""
    release = releases.DEFAULT if base == "official" else releases.representative(base)
    return [role_cell(release, base, architecture) for architecture in releases.architectures(release, base)]


def changed(paths):
    """The automatic steps of a change: no functional test, and one release
    of each base. Every base means those of the default release."""
    units, helpers, bases = set(), set(), set()
    for path in paths:
        if path != GENERATED and any(fnmatchcase(path, pattern) for pattern in DOCUMENTATION):
            continue
        rule = next((rule[1:] for rule in RULES if fnmatchcase(path, rule[0])), (ALL, (), ()))
        for chosen, names, every in zip((units, helpers, bases), rule, (UNITS, HELPERS, default_bases())):
            chosen.update(every if names == ALL else names)
    return steps(units,
                 [helper_cell(helper, architecture) for helper in HELPERS if helper in helpers
                  for architecture in releases.ARCHITECTURES],
                 [cell for base in releases.VARIANTS if base in bases for cell in base_cells(base)])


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
        one_of(helper + " test", test, (CHECK, *tests))
    if test == CHECK or not tests:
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
    one_of("published helper", helper, HELPERS)
    tests = [(test, release) for release in (releases.helper_releases(helper) if helper in extension_test.TESTS else ())
             for test in extension_test.TESTS[helper]]
    return steps(("check",), [helper_cell(helper, architecture, tests) for architecture in releases.ARCHITECTURES])


def role_publication(release):
    """The bases of one release, official first, each with its cohorts."""
    releases.single(release)
    cells = [role_cell(release, variant, architecture) for variant in releases.VARIANTS
             for architecture in releases.ARCHITECTURES if (variant, architecture) in releases.cohorts(release)]
    return {"units": steps(("check", "distros", "roles"))["units"],
            "bases": [{"variant": variant, "cohorts": [cell for cell in cells if cell["variant"] == variant]}
                      for variant in releases.VARIANTS if any(cell["variant"] == variant for cell in cells)]}


def listing():
    lines = ["/ci run <check> [on <release|codename|all>] [amd64|arm64]", "",
             "Without a release a check uses " + releases.DEFAULT + "; without an architecture it uses both.", "",
             "unit [" + "|".join(UNITS) + "]"]
    for helper in HELPERS:
        tests = extension_test.TESTS.get(helper)
        lines.append(helper + " [" + "|".join((CHECK, *(tests or ()))) + "]"
                     + (" on " + ", ".join(extension_test.candidates(helper)) if tests else ""))
    lines += ["roles [" + "|".join(releases.VARIANTS) + "]", "scenario <name> [" + "|".join(releases.VARIANTS) + "]",
              "  names: " + ", ".join(SCENARIOS)]
    for variant in releases.VARIANTS:
        lines.append("  " + variant + " on " + ", ".join(
            name + ("" if len(arches) == len(releases.ARCHITECTURES) else " (" + arches[0] + " only)")
            for name in releases.names() for arches in [releases.architectures(name, variant)] if arches))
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
