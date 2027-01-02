"""Write docs/CATALOGUE.md from the release data of this directory.

  python3 -m catalog.document

catalog/tests/test_document.py fails when the page differs from the data.
"""
import json
from pathlib import Path
import sys

from catalog import releases

PAGE = Path(__file__).resolve().parents[1] / "docs" / "CATALOGUE.md"
INTRODUCTION = """<!-- Generated from catalog/releases.json and catalog/bases.json by "python3 -m catalog.document". Do not edit. -->
# Catalogue

Role images of %d Ceph releases are published, from %s to %s. The tables
below show the variants and architectures of each release; the sections after
them list the roles, the helpers and the known defects. %s is the default
release of the commands in this repository.

An image is `ghcr.io/jsyoo5b/ceph-testcontainers-<role>:<variant>-<release>`,
for example `%s`.
`docker.io/jsyoo5b` has the same repositories and tags.
"""


def load_notes(path=None):
    """(defects, gaps): the known defects of releases, and the packages that a
    base lacks. Both name catalogued releases, and a gap nothing that can be built."""
    data = json.loads((path or releases.CATALOGUE).read_text())
    defects, gaps = data["defects"], data["gaps"]
    if any(item["releases"] != "all" and not set(item["releases"]) <= set(releases.RELEASES) for item in defects + gaps):
        raise ValueError("A defect or a gap names a release that is not catalogued")
    if any(set(item["architectures"]) & set(releases.BASES[item["base"]].get(name, ())) for item in gaps for name in item["releases"]):
        raise ValueError("A gap names packages that bases.json lists")
    return defects, gaps


def code(values):
    return ", ".join("`" + value + "`" for value in values)


def table(header, rows):
    return "\n".join("| " + " | ".join(row) + " |" for row in [header, ["---"] * len(header), *rows])


def published_variants(names):
    """The variants that any of the releases has published, in catalogue order."""
    return [variant for variant in (*releases.VARIANTS, *releases.FORMER_VARIANTS)
            if any(releases.published_roles(name, variant) for name in names)]


def release_table(names):
    """One row for each release: what each of its variants is built on, and for
    which architectures."""
    variants = published_variants(names)
    rows = []
    for name in names:
        architectures = releases.published_architectures(name)
        rows.append([name] + [
            "none" if variant not in architectures else
            (releases.packaged(name, variant) + ": " if variant in releases.FORMER_VARIANTS else "")
            + ", ".join(architectures[variant]) for variant in variants])
    return table(["Release", *("`" + releases.tag_name(variant) + "`" for variant in variants)], rows)


def role_table(names):
    rows = []
    for variant in published_variants(names):
        published = {}
        for name in names:
            roles = releases.published_roles(name, variant)
            if roles:
                published.setdefault(roles, []).append(name)
        tag = "`" + releases.tag_name(variant) + "`"
        for roles, having in published.items():
            if len(having) == len(names):
                covered = "every release"
            elif len(published) == 1:
                covered = "every release that has " + tag + " images"
            else:
                covered = ", ".join(having)
            rows.append([tag, covered, code(roles)])
    return table(["Variant", "Releases", "Roles"], rows)


def helper_table(names):
    rows = []
    for helper in releases.TARGETED_HELPERS:
        tested = [name for name in names if name in releases.helper_releases(helper)]
        reasons = {}
        for name in names:
            reason = releases.helper_unsupported(name, helper)
            if reason:
                reasons.setdefault(reason, []).append(name)
        untested = [name for name in names if name not in tested and not releases.helper_unsupported(name, helper)]
        rows.append([helper, ", ".join(tested), ", ".join(untested) or "none",
                     " ".join(", ".join(having) + ": " + reason for reason, having in reasons.items()) or "none"])
    return table(["Helper", "Tested", "Not tested", "Cannot work"], rows)


def unpublished_table():
    """The bases that can be built for a release but have no published image of it."""
    rows = []
    published = releases.published()
    official = [name for name in releases.RELEASES if name not in published]
    if official:
        rows.append(["official", ", ".join(official), code(releases.roles("official"))])
    for base, available in releases.BASES.items():
        names = [name for name in available if name not in published or not any(
            releases.published_roles(name, variant) and releases.packaged(name, variant) == base
            for variant in (base, *releases.FORMER_VARIANTS))]
        if names:
            missing = releases.UNAVAILABLE_ROLES.get(base, {})
            rows.append([base, ", ".join(names), code(role for role in releases.ROLES if role not in missing)])
    return table(["Base", "Releases", "Roles"], rows) if rows else "None."


def render():
    names = [name for name in releases.RELEASES if name in releases.published()]
    defects, gaps = load_notes()
    parts = [INTRODUCTION % (len(names), names[0], names[-1], releases.DEFAULT,
                             releases.published_role(releases.DEFAULT, "official", "essential"))]
    parts += ["## Releases\n", "`official` is extracted from the official image. The `debian` and `ubuntu` tags do not",
              "name the OS version that they are built on, so their columns do.\n"]
    for codename in dict.fromkeys(releases.release(name)["codename"] for name in names):
        parts += ["### " + codename.capitalize() + "\n",
                  release_table([name for name in names if releases.release(name)["codename"] == codename]) + "\n"]
    parts += ["### Missing architectures and bases\n", table(["Base", "Releases", "Architectures", "Reason"], [
        [gap["base"], ", ".join(gap["releases"]), ", ".join(gap["architectures"]), gap["reason"]] for gap in gaps]) + "\n"]
    parts += ["## Roles\n", role_table(names) + "\n"]
    levels = {}
    for name in names:
        level = releases.cpu_baseline(name, "official", "amd64")
        if level:
            levels.setdefault(level, []).append(name)
    parts += ["## Known defects and limits\n", table(["Releases", "Defect or limit"], [
        [item["releases"] if item["releases"] == "all" else ", ".join(item["releases"]), item["defect"]] for item in defects] + [
        [", ".join(having), "The official amd64 image, and the `official` roles extracted from it, need an " + level + " CPU."]
        for level, having in levels.items()]) + "\n"]
    parts += ["## Helpers\n", "The releases on which the functional tests of a helper passed. The `blockio`, `insmoder`",
              "and `fs` helpers do not depend on the Ceph release.\n", helper_table(names) + "\n"]
    parts += ["## Not published\n", "Use `bin/extract-roles` on the official image or on a source built with `bin/build-source` for a distribution base.\n",
              unpublished_table() + "\n"]
    return "\n".join(parts)


if __name__ == "__main__":
    PAGE.write_text(render())
    sys.exit(0)
