"""Ceph releases this repository builds, checks and publishes, with their exact inputs.

Every image input that depends on the Ceph release lives in releases.json: the
official source index and its native children, and for each distribution its
pinned base image, the download.ceph.com suite, the exact package versions and
the APT metadata that establishes them. A variant/architecture cohort that has
no usable input is listed as unavailable with its reason, and a cohort whose
source executables need a newer x86-64 level names it (docs/RELEASES.md).

A published release also names the roles each variant has published. Consumers
select those images by tag; no digest of a published image is recorded here.
It also lists the helpers that passed their functional test on it, which is
what a publication of the helper tests again, and any helper that cannot work
on it with the reason.
"""
import json
from pathlib import Path
import platform
import re

DEFAULT = "20.2.4"
VARIANTS = ("official", "debian", "ubuntu")
DISTRIBUTIONS = ("debian", "ubuntu")
# The base OS version of each package suite, which names its directory in distros/.
BASES = {"bookworm": "debian-12", "jammy": "ubuntu-22.04", "noble": "ubuntu-24.04"}
# Bases with a source image outside the catalogue, which are never published.
EXPERIMENTAL = {"alpine-3.24": {"19.2.4": ("amd64", "arm64")}}
ARCHITECTURES = ("amd64", "arm64")
ROLES = ("essential", "client", "cephfs", "rbd-aux", "rgw", "all")
# Optional roles, published only for the listed variants: mgr-modules is
# extracted from the official image's MGR module bundle.
OPTIONAL_ROLES = {"mgr-modules": ("official",)}
# The helpers whose functional test runs against a Ceph release.
TARGETED_HELPERS = ("netem", "capture", "clock")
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
                "codename", "published", "helpers"}:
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
                        or value.get("suite") not in BASES):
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
        if "helpers" in entry:
            if "published" not in entry:
                raise ValueError("Helpers are tested on published releases only: " + name)
            validate_helpers(name, entry["helpers"])
    return data["releases"]


def validate_published(name, value, available):
    """The published roles of a release: official and any other available
    variant that has been published, each with every baseline role and only the
    optional roles that variant publishes."""
    if not isinstance(value, dict) or not {"official"} <= set(value) <= available:
        raise ValueError("A published release names the roles of official and of other available variants: " + name)
    for variant, published_roles in value.items():
        if (not isinstance(published_roles, list) or len(published_roles) != len(set(published_roles))
                or not set(ROLES) <= set(published_roles) <= set(ROLES) | {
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


def single(value):
    """Exactly one catalogued patch version, as a release-writing entry point
    requires: never all, a list, a pattern or an empty selection."""
    if not isinstance(value, str) or not VERSION.fullmatch(value) or value not in RELEASES:
        raise ValueError("Select exactly one catalogued Ceph patch version, not " + repr(value))
    return value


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


def native_architecture():
    return "arm64" if platform.machine() in ("aarch64", "arm64") else "amd64"


def base(name, distribution):
    """The base OS version that a distribution builds a release on, or None."""
    values = release(name)[distribution]
    return BASES[values["suite"]] if values["architectures"] else None


def prepared():
    """The releases and architectures that a source image can be built for on
    each base: {base: {release: architectures}}, the default release first."""
    result = {value: {} for value in BASES.values()}
    for name in names():
        for distribution in DISTRIBUTIONS:
            if base(name, distribution):
                result[base(name, distribution)][name] = tuple(release(name)[distribution]["architectures"])
    return {**result, **EXPERIMENTAL}


def representative(value):
    """The release that stands for a base in the checks of a change: the
    default release, or the last catalogued one that the base has."""
    available = list(prepared()[value])
    return DEFAULT if DEFAULT in available else available[-1]


def listing():
    """One line for each release, with every base prepared for it. A star
    marks a release whose role images are published."""
    lines = []
    for name in names():
        bases = [("official", release(name)["official"]["architectures"])]
        bases += [(value, releases[name]) for value, releases in prepared().items()
                  if name in releases and value not in EXPERIMENTAL]
        lines.append("%-8s %-9s %s" % (name + ("*" if "published" in RELEASES[name] else ""), release(name)["codename"], "  ".join(
            value + ("" if len(arches) == len(ARCHITECTURES) else " (" + arches[0] + " only)") for value, arches in bases)))
    lines += ["", "* role images are published; " + DEFAULT + " is the default release"]
    lines += [value + " builds only " + ", ".join(releases) + ", as an experiment that is not published"
              for value, releases in EXPERIMENTAL.items()]
    return "\n".join(lines)
