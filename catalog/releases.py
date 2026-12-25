"""Ceph releases this repository builds, checks and publishes.

releases.json holds the official image of every release: the source index and
its native children, by digest, and the newer x86-64 level that a child's
executables need, if any. bases.json lists, for each base OS version in
distros/, the releases that have packages for it and their architectures; a
combination that is not listed has no usable packages. document.py writes
docs/CATALOGUE.md from both files.

A variant is official or one of those bases. A published release also names
the roles each variant has published. Consumers select those images by tag; no
digest of a published image is recorded here. It also lists the helpers that
passed their functional test on it, which is what a publication of the helper
tests again, and any helper that cannot work on it with the reason.
"""
import json
from pathlib import Path
import platform
import re

DEFAULT = "20.2.4"
ARCHITECTURES = ("amd64", "arm64")
ROLES = ("essential", "client", "cephfs", "rbd-aux", "rgw", "all")
# Optional roles, published only for the listed variants: mgr-modules is
# extracted from the official image's MGR module bundle.
OPTIONAL_ROLES = {"mgr-modules": ("official",)}
# The roles that a base cannot provide, with the reason. They are neither
# checked nor published.
NO_RENAMEAT2 = "the immutable object cache needs renameat2 in libc, and Alpine 3.23's musl 1.2.5 has none"
UNAVAILABLE_ROLES = {"alpine-3.23": {"rbd-aux": NO_RENAMEAT2, "all": "it includes rbd-aux: " + NO_RENAMEAT2}}
# The helpers whose functional test runs against a Ceph release.
TARGETED_HELPERS = ("netem", "capture", "clock")
RUNNERS = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
CATALOGUE = Path(__file__).with_name("releases.json")
BASE_CATALOGUE = Path(__file__).with_name("bases.json")
# Tags published before a tag named its base OS version, with the bases that
# they were built on. They receive no new release.
FORMER_VARIANTS = {"debian": ("debian-12",), "ubuntu": ("ubuntu-24.04", "ubuntu-22.04")}
# Every role and helper has its own repository, with the same tags on each registry.
NAMESPACES = ("ghcr.io/jsyoo5b", "docker.io/jsyoo5b")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")


def load_bases(path=None):
    """{base: {release: architectures}}, the releases that have packages for each base."""
    data = json.loads((path or BASE_CATALOGUE).read_text())
    for base, available in data.items():
        if not re.fullmatch(r"[a-z]+-[0-9]+(\.[0-9]+)?", base) or not available:
            raise ValueError("Invalid base OS version: " + repr(base))
        for name, arches in available.items():
            if (not VERSION.fullmatch(name) or not isinstance(arches, list) or not arches
                    or len(arches) != len(set(arches)) or not set(arches) <= set(ARCHITECTURES)):
                raise ValueError("Invalid packages of " + base + ": " + repr(name))
    return data


BASES = load_bases()
VARIANTS = ("official", *BASES)


def load(path=None):
    data = json.loads((path or CATALOGUE).read_text())
    if data.get("schema") != 1 or not isinstance(data.get("releases"), dict) or DEFAULT not in data["releases"]:
        raise ValueError("Invalid release catalogue")
    for name, entry in data["releases"].items():
        if not VERSION.fullmatch(name) or not {"official", "codename"} <= set(entry) <= {
                "official", "codename", "published", "helpers"}:
            raise ValueError("Invalid catalogued release: " + name)
        value = entry["official"]
        prefix = "quay.io/ceph/ceph:v" + name + "@"
        if not value.get("source", "").startswith(prefix) or not DIGEST.fullmatch(value["source"][len(prefix):]):
            raise ValueError("Official input must pin its exact release digest")
        children = value.get("children")
        if not children or not set(children) <= set(ARCHITECTURES) or any(not DIGEST.fullmatch(d) for d in children.values()):
            raise ValueError("Official platform digests are incomplete")
        baseline = value.get("cpu_baseline", {})
        if (not isinstance(baseline, dict) or not set(baseline) <= set(children) & {"amd64"}
                or any(not re.fullmatch(r"x86-64-v[234]", str(level)) for level in baseline.values())):
            raise ValueError("A CPU baseline names the x86-64 level of an available amd64 image")
        if "published" in entry:
            validate_published(name, entry["published"])
        if "helpers" in entry:
            if "published" not in entry:
                raise ValueError("Helpers are tested on published releases only: " + name)
            validate_helpers(name, entry["helpers"])
    return data["releases"]


def packaged(name, variant):
    """The base whose packages a published variant other than official holds, or None."""
    return next((base for base in FORMER_VARIANTS.get(variant, (variant,)) if name in BASES.get(base, {})), None)


def validate_published(name, value):
    """The published roles of a release: official and any other variant that
    has been published, each with every baseline role that its base can
    provide and only the optional roles that variant publishes."""
    if (not isinstance(value, dict) or "official" not in value
            or any(variant != "official" and not packaged(name, variant) for variant in value)):
        raise ValueError("A published release names the roles of official and of other available variants: " + name)
    for variant, published_roles in value.items():
        baseline = set(ROLES) - set(UNAVAILABLE_ROLES.get(variant, ()))
        if (not isinstance(published_roles, list) or len(published_roles) != len(set(published_roles))
                or not baseline <= set(published_roles) <= baseline | {
                    role for role, variants in OPTIONAL_ROLES.items() if variant in variants}):
            raise ValueError("Published roles differ from the role contract: " + name + " " + variant)


def validate_helpers(name, value):
    """The helpers that passed their functional test on a release, and those
    that cannot work on it, each with its reason."""
    if not isinstance(value, dict) or not {"supported"} <= set(value) <= {"supported", "unsupported"}:
        raise ValueError("Helpers are listed as supported or unsupported: " + name)
    supported, unsupported = value["supported"], value.get("unsupported", {})
    if (not isinstance(supported, list) or len(supported) != len(set(supported)) or not isinstance(unsupported, dict)
            or not set(supported) | set(unsupported) <= set(TARGETED_HELPERS) or set(supported) & set(unsupported)
            or any(not isinstance(reason, str) or not reason.strip() for reason in unsupported.values())):
        raise ValueError("Invalid helper support: " + name)


RELEASES = load()
if any(name not in RELEASES for available in BASES.values() for name in available):
    raise ValueError("A base lists a release that is not catalogued")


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
    if architecture not in value["children"]:
        raise KeyError("Release " + name + " has no official " + str(architecture) + " image")
    return value["source"].split("@", 1)[0] + "@" + value["children"][architecture]


def cpu_baseline(name, variant, architecture):
    """The x86-64 level a cohort's source executables require, or None."""
    return release(name)["official"].get("cpu_baseline", {}).get(architecture) if variant == "official" else None


def architectures(name, variant):
    """The architectures of a release that a variant can be built for."""
    if variant not in VARIANTS:
        raise KeyError("Unknown variant " + repr(variant))
    available = release(name)["official"]["children"] if variant == "official" else BASES[variant].get(name, ())
    return tuple(a for a in ARCHITECTURES if a in available)


def cohorts(name):
    """The (variant, architecture) cohorts that can be built."""
    return {(variant, architecture) for variant in VARIANTS for architecture in architectures(name, variant)}


def single(value):
    """Exactly one catalogued patch version, as a release-writing entry point
    requires: never all, a list, a pattern or an empty selection."""
    if not isinstance(value, str) or not VERSION.fullmatch(value) or value not in RELEASES:
        raise ValueError("Select exactly one catalogued Ceph patch version, not " + repr(value))
    return value


def roles(variant):
    """The roles a variant publishes: the baseline roles and all, without those
    that its base cannot provide, then its optional roles."""
    if variant not in VARIANTS:
        raise KeyError("Unknown variant " + repr(variant))
    return (tuple(role for role in ROLES if role not in UNAVAILABLE_ROLES.get(variant, ()))
            + tuple(role for role, variants in OPTIONAL_ROLES.items() if variant in variants))


def published():
    """The releases that have published role images, the default first."""
    return [name for name in names() if "published" in RELEASES[name]]


def helper_releases(helper):
    """The published releases that list the helper as supported: it passed its
    functional test there, and every publication of it tests them again."""
    if helper not in TARGETED_HELPERS:
        raise KeyError("Helper " + repr(helper) + " has no release targets; known: " + ", ".join(TARGETED_HELPERS))
    return [name for name in published() if helper in RELEASES[name].get("helpers", {}).get("supported", ())]


def helper_targets(helper, name):
    """The images of a release that a helper's functional test runs against:
    the official image, and for a helper that a consumer joins or copies into
    role containers also the essential role."""
    if helper not in TARGETED_HELPERS:
        raise KeyError("Helper " + repr(helper) + " has no release targets; known: " + ", ".join(TARGETED_HELPERS))
    return [official(name)] + ([published_role(name, "official", "essential")] if helper != "capture" else [])


def helper_unsupported(name, helper):
    """Why a helper cannot work on a release, or None."""
    return release(name).get("helpers", {}).get("unsupported", {}).get(helper)


def published_roles(name, variant):
    """The roles a published release has published for a variant, in role
    order. An optional role is absent until a publication of its release
    has added it."""
    entry = release(name)
    if "published" not in entry:
        raise KeyError("Release " + name + " has no published role images")
    if variant not in VARIANTS + tuple(FORMER_VARIANTS):
        raise KeyError("Unknown variant " + repr(variant))
    known = ROLES + tuple(OPTIONAL_ROLES)
    return tuple(role for role in known if role in entry["published"].get(variant, ()))


def published_architectures(name):
    """{variant: architectures} of the published variants of a release."""
    return {variant: architectures(name, "official" if variant == "official" else packaged(name, variant))
            for variant in (*VARIANTS, *FORMER_VARIANTS) if published_roles(name, variant)}


def tag_name(variant):
    """How an image tag names a variant: ubuntu-24.04 is ubuntu24.04."""
    return variant.replace("-", "")


def repository(name, namespace=NAMESPACES[0]):
    """The repository of a role or a helper."""
    return namespace + "/ceph-testcontainers-" + name


def role_tag(name, variant, role):
    """The tag of a release role index, on GHCR."""
    return repository(role) + ":" + tag_name(variant) + "-" + name


def published_role(name, variant, role):
    """The tag reference of a published role index."""
    if role not in published_roles(name, variant):
        raise KeyError("Release " + name + " has published no " + variant + " " + role + " role")
    return role_tag(name, variant, role)


def native_architecture():
    return "arm64" if platform.machine() in ("aarch64", "arm64") else "amd64"


def representative(base):
    """The release that stands for a base in the checks of a change: the
    default release, or the last one that the base has."""
    available = list(BASES[base])
    return DEFAULT if DEFAULT in available else available[-1]


def listing():
    """One line for each release, with every variant that can be built. A star
    marks a release whose role images are published."""
    lines = []
    for name in names():
        available = [(variant, architectures(name, variant)) for variant in VARIANTS]
        lines.append("%-8s %-9s %s" % (name + ("*" if "published" in RELEASES[name] else ""), release(name)["codename"], "  ".join(
            variant + ("" if len(arches) == len(ARCHITECTURES) else " (" + arches[0] + " only)")
            for variant, arches in available if arches)))
    missing = [base + " has no " + role + " role: " + reason
               for base, unavailable in UNAVAILABLE_ROLES.items() for role, reason in unavailable.items()]
    return "\n".join([*lines, "", *missing, "* role images are published; " + DEFAULT + " is the default release"])
