#!/usr/bin/env python3
"""Ceph releases this repository builds, checks and publishes, with their exact inputs.

Every image input that depends on the Ceph release lives in releases.json: the
official source index and its native children, and for each distribution its
pinned base image, the download.ceph.com suite, the exact package versions and
the APT metadata that establishes them. A variant/architecture cohort that has
no usable input is listed as unavailable with its reason, and a cohort whose
source executables need a newer x86-64 level names it (docs/RELEASES.md).

A published release also names the roles each variant has published. Consumers
select those images by tag; no digest of a published image is recorded here.
"""
import argparse
import json
from pathlib import Path
import re
import shlex
import sys

DEFAULT = "20.2.4"
VARIANTS = ("official", "debian", "ubuntu")
DISTRIBUTIONS = ("debian", "ubuntu")
ARCHITECTURES = ("amd64", "arm64")
ROLES = ("essential", "client", "cephfs", "rbd-aux", "rgw", "all")
# Optional roles, published only for the listed variants: mgr-modules is
# extracted from the official image's MGR module bundle.
OPTIONAL_ROLES = {"mgr-modules": ("official",)}
RUNNERS = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
CATALOGUE = Path(__file__).with_name("releases.json")
REGISTRY = "ghcr.io/jsyoo5b/ceph-testcontainers-images"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")


def load(path=None):
    data = json.loads((path or CATALOGUE).read_text())
    if data.get("schema") != 1 or not isinstance(data.get("releases"), dict) or DEFAULT not in data["releases"]:
        raise ValueError("Invalid release catalogue")
    for name, entry in data["releases"].items():
        if not VERSION.fullmatch(name) or not set(VARIANTS) | {"codename"} <= set(entry) <= set(VARIANTS) | {
                "codename", "published"}:
            raise ValueError("Invalid catalogued release: " + name)
        for variant in VARIANTS:
            value = entry[variant]
            arches = value.get("architectures")
            if (not isinstance(arches, list) or len(arches) != len(set(arches))
                    or not set(arches) <= set(ARCHITECTURES)):
                raise ValueError("Invalid catalogued architectures")
            unavailable = value.get("unavailable", {})
            if (not isinstance(unavailable, dict) or set(unavailable) != set(ARCHITECTURES) - set(arches)
                    or any(not isinstance(reason, str) or not reason.strip() for reason in unavailable.values())):
                raise ValueError("Every unavailable architecture needs an explicit reason")
            if not arches:
                if variant == "official" or set(value) != {"architectures", "unavailable"}:
                    raise ValueError("Only a distribution without inputs can omit all architectures")
                continue
            if variant == "official":
                prefix = "quay.io/ceph/ceph:v" + name + "@"
                if not value.get("source", "").startswith(prefix) or not DIGEST.fullmatch(value["source"][len(prefix):]):
                    raise ValueError("Official input must pin its exact release digest")
                if set(value.get("children", {})) != set(arches) or any(not DIGEST.fullmatch(d) for d in value["children"].values()):
                    raise ValueError("Official platform digests are incomplete")
            else:
                if (not value.get("base", "").startswith(value.get("base_name", "") + "@")
                        or not DIGEST.fullmatch(value["base"].split("@", 1)[-1])
                        or not value.get("package", "").startswith(name + "-")
                        or value.get("suite") not in ("bookworm", "jammy", "noble")):
                    raise ValueError("Distribution input must pin its base and matching Ceph package")
                extras = value.get("mgr_packages")
                if not isinstance(extras, str):
                    raise ValueError("Manager package inputs must be explicit")
                for extra in extras.split():
                    package, separator, version = extra.partition("=")
                    if package.startswith("ceph-") and (not separator or version != value["package"]):
                        raise ValueError("Extra Ceph packages must pin the matching package version")
            baseline = value.get("cpu_baseline", {})
            if (not isinstance(baseline, dict) or not set(baseline) <= set(arches) & {"amd64"}
                    or any(not re.fullmatch(r"x86-64-v[234]", str(level)) for level in baseline.values())):
                raise ValueError("A CPU baseline names the x86-64 level of an available amd64 cohort")
        if "published" in entry:
            available = {v for v in VARIANTS if entry[v]["architectures"]}
            validate_published(name, entry["published"], available)
    return data["releases"]


def validate_published(name, value, available):
    """The published roles of a release: every available variant, each with every
    baseline role and only the optional roles that variant publishes."""
    if not isinstance(value, dict) or set(value) != available:
        raise ValueError("A published release names the published roles of every available variant: " + name)
    for variant, published_roles in value.items():
        if (not isinstance(published_roles, list) or len(published_roles) != len(set(published_roles))
                or not set(ROLES) <= set(published_roles) <= set(ROLES) | {
                    role for role, variants in OPTIONAL_ROLES.items() if variant in variants}):
            raise ValueError("Published roles differ from the role contract: " + name + " " + variant)


RELEASES = load()


def release(name):
    if name not in RELEASES:
        raise KeyError("Unknown Ceph release " + repr(name) + "; known: " + ", ".join(RELEASES))
    return RELEASES[name]


def names():
    """Every catalogued release, the default first."""
    return [DEFAULT] + [name for name in RELEASES if name != DEFAULT]


def official(name, architecture=None):
    """The official source index, or with an architecture its pinned native child."""
    value = release(name)["official"]
    if architecture is None:
        return value["source"]
    if architecture not in value["architectures"]:
        raise KeyError("Release " + name + " has no official " + str(architecture) + " image")
    return value["source"].split("@", 1)[0] + "@" + value["children"][architecture]


def cpu_baseline(name, variant, architecture):
    """The x86-64 level a cohort's source executables require, or None."""
    return release(name)[variant].get("cpu_baseline", {}).get(architecture)


def cohorts(name):
    """The (variant, architecture) cohorts whose inputs are available."""
    entry = release(name)
    return {(variant, architecture) for variant in VARIANTS for architecture in entry[variant]["architectures"]}


def selected(value):
    """'all' or distinct comma-separated catalogued releases, in that order."""
    chosen = list(RELEASES) if value == "all" else value.split(",")
    if not chosen or len(chosen) != len(set(chosen)) or any(name not in RELEASES for name in chosen):
        raise ValueError("Select distinct catalogued releases or all")
    return chosen


def single(value):
    """Exactly one catalogued patch version, as a release-writing entry point
    requires: never all, a list, a pattern or an empty selection."""
    if not isinstance(value, str) or not VERSION.fullmatch(value) or value not in RELEASES:
        raise ValueError("Select exactly one catalogued Ceph patch version, not " + repr(value))
    return value


def plan(value, one=False):
    """The selected releases and the native matrix of their available cohorts.
    With one, the selection must be exactly one catalogued patch version."""
    chosen = [single(value)] if one else selected(value)
    available = {name: cohorts(name) for name in chosen}
    return {"releases": chosen, "matrix": {"include": [
        {"release": name, "variant": variant, "architecture": architecture, "runner": RUNNERS[architecture]}
        for name in chosen for variant in VARIANTS for architecture in ARCHITECTURES
        if (variant, architecture) in available[name]]}}


def roles(variant):
    """The published roles of a variant: the baseline roles, all, then its optional roles."""
    if variant not in VARIANTS:
        raise KeyError("Unknown variant " + repr(variant))
    return ROLES + tuple(role for role, variants in OPTIONAL_ROLES.items() if variant in variants)


def build_args(name, distribution):
    """Docker build arguments for one distribution image of a release."""
    if distribution not in DISTRIBUTIONS:
        raise KeyError("Unknown distribution " + repr(distribution))
    values = release(name)[distribution]
    if not values["architectures"]:
        raise KeyError("No " + distribution + " inputs for " + name)
    return {"BASE_IMAGE": values["base"], "BASE_NAME": values["base_name"], "CEPH_RELEASE": name,
            "CEPH_SUITE": values["suite"], "CEPH_PACKAGE_VERSION": values["package"],
            "CEPH_MGR_PACKAGES": values["mgr_packages"]}


def published():
    """The releases that have published role images, the default first."""
    return [name for name in names() if "published" in RELEASES[name]]


def clock_releases():
    """Published releases whose official and essential images can load clock v1."""
    # These official bases predate GLIBC_2.34, required by the interposer.
    return [name for name in published() if name not in ("18.2.0", "18.2.1", "18.2.2")]


def published_roles(name, variant):
    """The roles a published release has published for a variant, in role
    order. An optional role is absent until a publication of its release
    has added it."""
    entry = release(name)
    if "published" not in entry:
        raise KeyError("Release " + name + " has no published role images")
    if variant not in VARIANTS:
        raise KeyError("Unknown variant " + repr(variant))
    return tuple(role for role in roles(variant) if role in entry["published"].get(variant, ()))


def role_tag(name, variant, role, architecture=None):
    """The tag of a release role index, or with an architecture of its platform image."""
    return REGISTRY + ":" + variant + "-" + name + "-" + role + ("-linux-" + architecture if architecture else "")


def published_role(name, variant, role):
    """The tag reference of a published role index."""
    if role not in published_roles(name, variant):
        raise KeyError("Release " + name + " has published no " + variant + " " + role + " role")
    return role_tag(name, variant, role)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="Print every catalogued release, default first")
    commands.add_parser("published", help="Print every release with published role images, default first")
    commands.add_parser("clock-releases", help="Print published releases compatible with the clock helper")
    official_parser = commands.add_parser("official", help="Print the official source image of a release")
    official_parser.add_argument("release")
    official_parser.add_argument("architecture", nargs="?", choices=ARCHITECTURES,
                                 help="Print the pinned native child instead of the index")
    arguments = commands.add_parser("build-args", help="Print docker --build-arg options as shell words")
    arguments.add_argument("release")
    arguments.add_argument("distribution", choices=DISTRIBUTIONS)
    role = commands.add_parser("role", help="Print the tag of a published role index")
    role.add_argument("release")
    role.add_argument("variant", choices=VARIANTS)
    role.add_argument("role", choices=ROLES + tuple(OPTIONAL_ROLES))
    plan_parser = commands.add_parser("plan", help="Print the releases and native matrix of available cohorts")
    selection = plan_parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--releases", help="all or comma-separated catalogued releases, for read-only checks")
    selection.add_argument("--release", help="exactly one catalogued patch version, for a publishing run")
    plan_parser.add_argument("--github-output", type=Path)
    args = parser.parse_args(argv)
    if args.command == "list":
        print("\n".join(names()))
    elif args.command == "published":
        print("\n".join(published()))
    elif args.command == "clock-releases":
        print("\n".join(clock_releases()))
    elif args.command == "official":
        print(official(args.release, args.architecture))
    elif args.command == "role":
        print(published_role(args.release, args.variant, args.role))
    elif args.command == "plan":
        value = plan(args.release, one=True) if args.release is not None else plan(args.releases)
        if args.github_output:
            with args.github_output.open("a") as output:
                for field in ("releases", "matrix"):
                    output.write(field + "=" + json.dumps(value[field], separators=(",", ":")) + "\n")
        print(json.dumps(value))
    else:
        # Shell words: a manager package list holds spaces.
        print(" ".join("--build-arg " + shlex.quote(key + "=" + value)
                       for key, value in build_args(args.release, args.distribution).items() if value))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyError as error:
        print(error.args[0], file=sys.stderr)
        sys.exit(2)
    except ValueError as error:
        print(error, file=sys.stderr)
        sys.exit(2)
