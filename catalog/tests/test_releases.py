import copy
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from catalog import releases

ROOT = Path(__file__).resolve().parents[2]


class ReleaseTests(unittest.TestCase):
    def test_every_release_pins_immutable_inputs_for_its_own_version(self):
        self.assertEqual(releases.names()[0], releases.DEFAULT)
        for name, release in releases.RELEASES.items():
            self.assertRegex(releases.official(name), r"^quay\.io/ceph/ceph:v" + re.escape(name) + r"@sha256:[0-9a-f]{64}$")
            for architecture in releases.architectures(name, "official"):
                self.assertEqual(releases.official(name, architecture),
                                 "quay.io/ceph/ceph:v" + name + "@" + release["official"]["children"][architecture])

    def test_catalogue_cohorts(self):
        both = releases.ARCHITECTURES
        # A new patch is a line of data: the totals follow the two files.
        official = json.loads((ROOT / "catalog" / "releases.json").read_text())["releases"]
        bases = json.loads((ROOT / "catalog" / "bases.json").read_text())
        self.assertEqual({(name, v, a) for name in releases.RELEASES for v, a in releases.cohorts(name)},
                         {(name, "official", a) for name, entry in official.items() for a in entry["official"]["children"]}
                         | {(name, base, a) for base, available in bases.items()
                            for name, arches in available.items() for a in arches})
        for name, expected in (
                ("18.2.0", {"official": both, "ubuntu-22.04": both}),
                ("18.2.7", {"official": both, "debian-12": ("amd64",), "ubuntu-22.04": both, "alpine-3.24": both}),
                ("19.2.3", {"official": both, "debian-12": ("amd64",), "ubuntu-22.04": both, "alpine-3.23": both}),
                ("19.2.4", {"official": both, "debian-12": both, "ubuntu-22.04": both, "alpine-3.24": both}),
                ("19.2.6", {"official": both, "debian-12": both, "ubuntu-22.04": ("amd64",)}),
                ("20.2.3", {"official": both, "debian-12": both, "ubuntu-22.04": both}),
                ("21.2.2", {"official": both, "debian-12": both, "ubuntu-24.04": both})):
            with self.subTest(release=name):
                self.assertEqual({v: releases.architectures(name, v) for v in releases.VARIANTS
                                  if releases.architectures(name, v)}, expected)
                self.assertEqual(releases.cohorts(name), {(v, a) for v, arches in expected.items() for a in arches})
        with self.assertRaises(KeyError):
            releases.official("21.2.0", "s390x")
        # Only Umbrella's official amd64 child needs a newer x86-64 level.
        for name in ("21.2.0", "21.2.1", "21.2.2"):
            self.assertEqual(releases.cpu_baseline(name, "official", "amd64"), "x86-64-v3")
        self.assertEqual({(releases.release(name)["codename"], v, a) for name in releases.RELEASES
                          for v, a in releases.cohorts(name) if releases.cpu_baseline(name, v, a)},
                         {("umbrella", "official", "amd64")})

    def test_reef_published_roles_match_the_promotions(self):
        for patch in (0, 1, 2, 4, 5, 6, 7, 8):
            name = f"18.2.{patch}"
            with self.subTest(release=name):
                self.assertIn(name, releases.published())
                self.assertEqual(releases.published_roles(name, "official"), releases.ROLES + ("mgr-modules",))
                self.assertEqual(releases.published_roles(name, "ubuntu"), releases.ROLES)
                self.assertEqual(releases.published_roles(name, "debian"), releases.ROLES if patch else ())

    def test_only_variants_with_packages_can_be_recorded_as_published(self):
        name = "18.2.0"
        entry = copy.deepcopy(releases.release(name))
        data = {"schema": 1, "releases": {name: entry, releases.DEFAULT: releases.release(releases.DEFAULT)}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "releases.json"
            entry["published"]["ubuntu-22.04"] = list(releases.ROLES)
            path.write_text(json.dumps(data))
            with mock.patch.dict(releases.RELEASES, releases.load(path)):
                self.assertEqual(releases.published_architectures(name),
                                 dict.fromkeys(("official", "ubuntu-22.04", "ubuntu"), releases.ARCHITECTURES))
                self.assertEqual(releases.published_role(name, "ubuntu-22.04", "all"),
                                 "ghcr.io/jsyoo5b/ceph-testcontainers-all:ubuntu22.04-18.2.0")
                with self.assertRaises(KeyError):
                    releases.published_role(name, "debian", "all")
            for variant in ("debian", "debian-12", "ubuntu-24.04", "ubuntu-26.04"):
                entry["published"] = {"official": list(releases.ROLES), variant: list(releases.ROLES)}
                path.write_text(json.dumps(data))
                with self.subTest(variant=variant), self.assertRaises(ValueError):
                    releases.load(path)

    def test_a_base_lists_versions_and_architectures_only(self):
        for base in releases.BASES:
            self.assertTrue((ROOT / "distros" / base / "Dockerfile").is_file(), base)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bases.json"
            for bad in ({"debian": {"20.2.6": ["amd64"]}}, {"debian-12": {}}, {"debian-12": {"20.2": ["amd64"]}},
                        {"debian-12": {"20.2.6": []}}, {"debian-12": {"20.2.6": ["amd64", "amd64"]}},
                        {"debian-12": {"20.2.6": ["s390x"]}}, {"debian-12": {"20.2.6": "amd64"}}):
                path.write_text(json.dumps(bad))
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    releases.load_bases(path)

    def test_a_role_that_a_base_cannot_provide_is_not_published(self):
        self.assertEqual(releases.roles("alpine-3.23"), ("essential", "client", "cephfs", "rgw"))
        self.assertEqual(releases.roles("alpine-3.24"), releases.ROLES)
        self.assertIn("alpine-3.23 has no rbd-aux role: ", releases.listing())
        for roles, valid in ((releases.roles("alpine-3.23"), True), (releases.ROLES, False)):
            value = {"official": list(releases.ROLES), "alpine-3.23": list(roles)}
            with self.subTest(roles=roles):
                if valid:
                    releases.validate_published("19.2.3", value)
                else:
                    with self.assertRaises(ValueError):
                        releases.validate_published("19.2.3", value)

    def test_the_list_shows_every_base_of_a_release(self):
        lines = {line.split()[0].rstrip("*"): line for line in releases.listing().splitlines()[:len(releases.RELEASES)]}
        self.assertEqual(set(lines), set(releases.RELEASES))
        self.assertIn("official  debian-12 (amd64 only)  ubuntu-22.04  alpine-3.24", lines["18.2.7"])

    def test_a_publishing_run_selects_exactly_one_catalogued_patch_version(self):
        self.assertEqual(releases.single("19.2.7"), "19.2.7")
        for bad in ("", "all", "ALL", "19.2.7,20.2.5", "19.2.7 20.2.5", "19.2.*", "*", "19.2", "19",
                    "19.2.99", " 19.2.7", "19.2.7\n", "latest", "v19.2.7", None):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                releases.single(bad)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "candidate.json"
            # Staging names one release, without a default.
            for argv in (["--release", "all"], ["--release", "19.2.7,20.2.5"], []):
                with self.subTest(stage=argv):
                    result = subprocess.run([sys.executable, "-m", "ci.publish", "stage", *argv,
                                             "--variant", "official", "--architecture", "amd64", "--reports", str(Path(temporary) / "absent"), "--revision", "a",
                                             "--run-id", "1-1", "--output", str(output)],
                                            capture_output=True, text=True, cwd=ROOT)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("--release", result.stderr)
                    self.assertFalse(output.exists())

    def test_published_releases_are_those_the_catalogue_marks_published(self):
        self.assertEqual(releases.published()[0], releases.DEFAULT)
        self.assertEqual(set(releases.published()),
                         {name for name, entry in releases.RELEASES.items() if "published" in entry})
        # A catalogued release that has not been published has no role tag.
        entry = {key: value for key, value in releases.release("19.2.0").items() if key != "published"}
        with mock.patch.dict(releases.RELEASES, {"19.2.0": entry}):
            self.assertNotIn("19.2.0", releases.published())
            with self.assertRaises(KeyError):
                releases.published_roles("19.2.0", "official")
            with self.assertRaises(KeyError):
                releases.published_role("19.2.0", "official", "essential")
        self.assertEqual(releases.published_role(releases.DEFAULT, "ubuntu", "rgw"),
                         "ghcr.io/jsyoo5b/ceph-testcontainers-rgw:ubuntu-" + releases.DEFAULT)

    def test_published_roles_name_the_tag_of_each_published_role(self):
        entry = copy.deepcopy(releases.release(releases.DEFAULT))
        entry["published"]["official"] = list(releases.ROLES)
        with mock.patch.dict(releases.RELEASES, {releases.DEFAULT: entry}):
            # An optional role that the release has not published is not selected.
            self.assertEqual(releases.published_roles(releases.DEFAULT, "official"), releases.ROLES)
            with self.assertRaises(KeyError):
                releases.published_role(releases.DEFAULT, "official", "mgr-modules")
            entry["published"]["official"].append("mgr-modules")
            self.assertEqual(releases.published_role(releases.DEFAULT, "official", "mgr-modules"),
                             "ghcr.io/jsyoo5b/ceph-testcontainers-mgr-modules:official-" + releases.DEFAULT)

    def test_no_tracked_file_records_published_image_digests(self):
        root = Path(releases.__file__).resolve().parents[1]
        self.assertFalse((root / ".github" / "ceph-role-images.json").exists())
        for name, entry in releases.RELEASES.items():
            for variant, roles in entry.get("published", {}).items():
                with self.subTest(release=name, variant=variant):
                    self.assertTrue(all(isinstance(role, str) and not role.startswith("sha256:") for role in roles))
        self.assertEqual(releases.published_role(releases.DEFAULT, "official", "essential"),
                         "ghcr.io/jsyoo5b/ceph-testcontainers-essential:official-" + releases.DEFAULT)

    def test_catalogue_rejects_unpinned_mixed_or_silently_missing_inputs(self):
        baseline = {"schema": 1, "releases": {name: copy.deepcopy(releases.release(name))
                                              for name in (releases.DEFAULT, "19.2.0")}}
        edits = (
            lambda e: e["official"].update(source="quay.io/ceph/ceph:v19.2.0"),
            lambda e: e["official"].update(source=e["official"]["source"].replace("v19.2.0@", "v20.2.4@")),
            lambda e: e["official"].update(children={}),
            lambda e: e["official"].update(cpu_baseline={"arm64": "x86-64-v3"}),
            lambda e: e["official"].update(cpu_baseline={"amd64": "haswell"}),
            lambda e: e["official"].update(cpu_baseline=["x86-64-v3"]),
            lambda e: e.update(debian={"architectures": ["amd64"]}),
            # A published release names the published roles of official and of
            # each other published variant: every baseline role, and an
            # optional role only where its variant publishes it.
            lambda e: e.update(published={"debian": list(releases.ROLES), "ubuntu": list(releases.ROLES)}),
            lambda e: e.update(published={v: [r for r in releases.ROLES if r != "rgw"] for v in ("official", "ubuntu-22.04")}),
            lambda e: e.update(published={v: list(releases.roles(v)) + ["mgr-modules"] for v in ("official", "ubuntu-22.04")}),
            lambda e: e.update(published={v: list(releases.ROLES) + ["essential"] for v in ("official", "ubuntu-22.04")}),
            lambda e: e.update(published={v: ["sha256:" + "1" * 64] for v in ("official", "ubuntu-22.04")}),
            lambda e: e.update(published=True),
            lambda e: e.update(other={}),
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "releases.json"
            path.write_text(json.dumps(baseline))
            self.assertEqual(set(releases.load(path)), {releases.DEFAULT, "19.2.0"})
            for edit in edits:
                data = copy.deepcopy(baseline)
                edit(data["releases"]["19.2.0"])
                path.write_text(json.dumps(data))
                with self.subTest(data=data), self.assertRaises(ValueError):
                    releases.load(path)
            # The default release must be catalogued.
            path.write_text(json.dumps({"schema": 1, "releases": {"19.2.0": baseline["releases"]["19.2.0"]}}))
            with self.assertRaises(ValueError):
                releases.load(path)


if __name__ == "__main__":
    unittest.main()
