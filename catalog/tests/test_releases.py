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
ALL_COHORTS = {(v, a) for v in releases.VARIANTS for a in releases.ARCHITECTURES}


class ReleaseTests(unittest.TestCase):
    def test_every_release_pins_immutable_inputs_for_its_own_version(self):
        self.assertEqual(releases.names()[0], releases.DEFAULT)
        for name, release in releases.RELEASES.items():
            self.assertRegex(releases.official(name), r"^quay\.io/ceph/ceph:v" + re.escape(name) + r"@sha256:[0-9a-f]{64}$")
            for architecture in release["official"]["architectures"]:
                self.assertEqual(releases.official(name, architecture),
                                 "quay.io/ceph/ceph:v" + name + "@" + release["official"]["children"][architecture])
            for distribution in releases.DISTRIBUTIONS:
                values = release[distribution]
                if not values["architectures"]:
                    self.assertEqual((name, distribution), ("18.2.0", "debian"))
                    self.assertEqual(set(values["unavailable"]), set(releases.ARCHITECTURES))
                    continue
                self.assertRegex(values["base"], r"^" + re.escape(values["base_name"]) + r"@sha256:[0-9a-f]{64}$")
                self.assertRegex(values["package"], r"^" + re.escape(name) + r"-1(?:" + values["suite"] + r"|~bpo12\+1)$")

    def test_catalogue_cohorts_and_unavailable_inputs(self):
        self.assertEqual(len(releases.RELEASES), 27)
        self.assertEqual(sum(len(releases.cohorts(name)) for name in releases.RELEASES), 148)
        self.assertEqual(releases.cohorts("20.2.4"), ALL_COHORTS)
        self.assertEqual(releases.cohorts("20.2.5"), ALL_COHORTS)
        self.assertEqual(releases.cohorts("21.2.0"), ALL_COHORTS)
        self.assertEqual(releases.cohorts("21.2.1"), ALL_COHORTS)
        for name in ("19.2.8", "20.2.6", "21.2.2"):
            self.assertEqual(releases.cohorts(name), ALL_COHORTS)
        for name in ("19.2.0", "19.2.1", "19.2.2", "19.2.3"):
            self.assertEqual(releases.cohorts(name), ALL_COHORTS - {("debian", "arm64")})
            self.assertIn("arm64", releases.release(name)["debian"]["unavailable"])
            self.assertEqual(releases.build_args(name, "debian")["CEPH_PACKAGE_VERSION"], name + "-1~bpo12+1")
        self.assertEqual(releases.cohorts("19.2.6"), ALL_COHORTS - {("ubuntu", "arm64")})
        evidence = releases.release("19.2.6")["ubuntu"]["unavailable_evidence"]["arm64"]
        self.assertEqual(evidence["classification"], "upstream_metadata_artifact_mismatch")
        self.assertNotEqual(evidence["expected"]["sha256"], evidence["observed"]["sha256"])
        self.assertNotEqual(evidence["expected"]["size"], evidence["observed"]["size"])
        with self.assertRaises(KeyError):
            releases.official("21.2.0", "s390x")
        # Only Umbrella's official amd64 child needs a newer x86-64 level.
        self.assertEqual({(name, v, a) for name in releases.RELEASES for v, a in releases.cohorts(name)
                          if releases.cpu_baseline(name, v, a)},
                         {(name, "official", "amd64") for name in ("21.2.0", "21.2.1", "21.2.2")})
        for name in ("21.2.0", "21.2.1", "21.2.2"):
            self.assertEqual(releases.cpu_baseline(name, "official", "amd64"), "x86-64-v3")

    def test_reef_plans_only_signed_distribution_inputs(self):
        reef = {f"18.2.{patch}" for patch in (0, 1, 2, 4, 5, 6, 7, 8)}
        self.assertEqual({name for name in releases.names() if name.startswith("18.")}, reef)
        for name in reef:
            expected = ALL_COHORTS - {("debian", "arm64")}
            if name == "18.2.0":
                expected -= {("debian", "amd64")}
            self.assertEqual(releases.cohorts(name), expected)
            for variant, arch in expected:
                if variant == "official":
                    continue
                args = releases.build_args(name, variant)
                suffix = "-1jammy" if variant == "ubuntu" else "-1~bpo12+1"
                self.assertEqual(args["CEPH_PACKAGE_VERSION"], name + suffix)
                extras = ["python3-distutils"]
                if name in ("18.2.0", "18.2.1", "18.2.2"):
                    extras.append("python3-bcrypt")
                self.assertEqual(args["CEPH_MGR_PACKAGES"].split(), extras)
                metadata = releases.release(name)[variant]["metadata"]
                self.assertIn("/debian-" + name + "/", metadata["release_url"])
                self.assertRegex(metadata["indexes"][arch]["sha256"], r"^[a-f0-9]{64}$")

    def test_reef_published_roles_match_the_promotions(self):
        for patch in (0, 1, 2, 4, 5, 6, 7, 8):
            name = f"18.2.{patch}"
            with self.subTest(release=name):
                self.assertIn(name, releases.published())
                self.assertEqual(releases.published_roles(name, "official"), releases.ROLES + ("mgr-modules",))
                self.assertEqual(releases.published_roles(name, "ubuntu"), releases.ROLES)
                self.assertEqual(releases.published_roles(name, "debian"), releases.ROLES if patch else ())

    def test_only_variants_with_inputs_can_be_recorded_as_published(self):
        name = "18.2.0"
        entry = copy.deepcopy(releases.release(name))
        data = {"schema": 1, "releases": {name: entry, releases.DEFAULT: releases.release(releases.DEFAULT)}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "releases.json"
            path.write_text(json.dumps(data))
            with mock.patch.dict(releases.RELEASES, releases.load(path)):
                self.assertEqual(releases.published_roles(name, "debian"), ())
                with self.assertRaises(KeyError):
                    releases.published_role(name, "debian", "all")
            entry["published"]["debian"] = list(releases.ROLES)
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                releases.load(path)
            del entry["published"]["debian"]
            entry["debian"]["unavailable"]["amd64"] = ""
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                releases.load(path)

    def test_build_args_select_the_release_repository(self):
        args = releases.build_args("19.2.5", "ubuntu")
        self.assertEqual((args["CEPH_RELEASE"], args["CEPH_SUITE"], args["CEPH_PACKAGE_VERSION"], args["CEPH_MGR_PACKAGES"]),
                         ("19.2.5", "jammy", "19.2.5-1jammy", "python3-distutils"))
        for name, suite in (("19.2.0", "jammy"), ("19.2.8", "jammy"), ("20.2.0", "jammy"),
                            ("20.2.3", "jammy"), ("20.2.4", "noble"), ("20.2.5", "noble"),
                            ("20.2.6", "noble"), ("21.2.0", "noble"), ("21.2.1", "noble"),
                            ("21.2.2", "noble")):
            args = releases.build_args(name, "ubuntu")
            self.assertEqual((args["CEPH_RELEASE"], args["CEPH_SUITE"], args["CEPH_PACKAGE_VERSION"]),
                             (name, suite, name + "-1" + suite))
        for name in ("21.2.0", "21.2.1", "21.2.2"):
            for variant in releases.DISTRIBUTIONS:
                args = releases.build_args(name, variant)
                version = args["CEPH_PACKAGE_VERSION"]
                self.assertEqual(args["CEPH_MGR_PACKAGES"],
                                 "ceph-mgr-mirroring=" + version + " ceph-mgr-snap-schedule=" + version)
                # Every pinned split MGR package has its pinned archive metadata.
                metadata = releases.release(name)[variant]["metadata"]["additional_packages"]
                for extra in args["CEPH_MGR_PACKAGES"].split():
                    package, _, pinned = extra.partition("=")
                    self.assertEqual(metadata[package]["version"], pinned)
        with self.assertRaises(KeyError):
            releases.build_args("18.2.0", "debian")

    def test_dockerfile_defaults_match_a_release_of_their_base(self):
        for base in releases.BASES.values():
            release = releases.representative(base)
            distribution, = (name for name in releases.DISTRIBUTIONS if releases.base(release, name) == base)
            dockerfile = (ROOT / "distros" / base / "Dockerfile").read_text()
            for key, value in releases.build_args(release, distribution).items():
                self.assertIn("ARG " + key + "=" + value, dockerfile)

    def test_the_prepared_bases_are_the_available_cohorts(self):
        prepared = releases.prepared()
        self.assertEqual(prepared["ubuntu-24.04"][releases.DEFAULT], ("amd64", "arm64"))
        self.assertNotIn("20.2.3", prepared["ubuntu-24.04"])
        self.assertIn("20.2.3", prepared["ubuntu-22.04"])
        self.assertNotIn("18.2.0", prepared["debian-12"])
        self.assertEqual(prepared["debian-12"]["18.2.8"], ("amd64",))
        for base in prepared:
            self.assertTrue((ROOT / "distros" / base / "Dockerfile").is_file(), base)
        lines = {line.split()[0].rstrip("*"): line for line in releases.listing().splitlines()[:len(releases.RELEASES)]}
        self.assertEqual(set(lines), set(releases.RELEASES))
        self.assertIn("official  debian-12 (amd64 only)  ubuntu-22.04", lines["18.2.8"])

    def test_a_publishing_run_selects_exactly_one_catalogued_patch_version(self):
        self.assertEqual(releases.single("19.2.7"), "19.2.7")
        for bad in ("", "all", "ALL", "19.2.7,20.2.5", "19.2.7 20.2.5", "19.2.*", "*", "19.2", "19",
                    "19.2.99", " 19.2.7", "19.2.7\n", "latest", "v19.2.7", None):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                releases.single(bad)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "promotion.json"
            # Staging and promotion name one release; neither has a default.
            for argv in (["--release", "all"], ["--release", "19.2.7,20.2.5"], []):
                with self.subTest(promote=argv):
                    result = subprocess.run([sys.executable, "-m", "ci.publish", "promote", *argv,
                                             "--candidates", str(Path(temporary) / "absent"), "--revision", "a",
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
        self.assertIn("19.2.0", releases.RELEASES)
        self.assertNotIn("19.2.0", releases.published())
        with self.assertRaises(KeyError):
            releases.published_roles("19.2.0", "official")
        with self.assertRaises(KeyError):
            releases.published_role("19.2.0", "official", "essential")
        self.assertEqual(releases.published_role(releases.DEFAULT, "ubuntu", "rgw"),
                         releases.REGISTRY + ":ubuntu-" + releases.DEFAULT + "-rgw")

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
                             releases.REGISTRY + ":official-" + releases.DEFAULT + "-mgr-modules")

    def test_no_tracked_file_records_published_image_digests(self):
        root = Path(releases.__file__).resolve().parents[1]
        self.assertFalse((root / ".github" / "ceph-role-images.json").exists())
        for name, entry in releases.RELEASES.items():
            for variant, roles in entry.get("published", {}).items():
                with self.subTest(release=name, variant=variant):
                    self.assertTrue(all(isinstance(role, str) and not role.startswith("sha256:") for role in roles))
        self.assertEqual(releases.published_role(releases.DEFAULT, "official", "essential"), releases.REGISTRY + ":official-" + releases.DEFAULT + "-essential")

    def test_catalogue_rejects_unpinned_mixed_or_silently_missing_inputs(self):
        baseline = {"schema": 1, "releases": {name: copy.deepcopy(releases.release(name))
                                              for name in (releases.DEFAULT, "19.2.0")}}
        edits = (
            lambda e: e["official"].update(source="quay.io/ceph/ceph:v19.2.0"),
            lambda e: e["official"].update(source=e["official"]["source"].replace("v19.2.0@", "v20.2.4@")),
            lambda e: e["official"].update(children={}),
            lambda e: e["debian"].update(package="20.2.4-1bookworm"),
            lambda e: e["debian"].update(unavailable={}),
            lambda e: e["ubuntu"].update(architectures=["amd64", "amd64"]),
            lambda e: e["ubuntu"].update(mgr_packages="ceph-mgr-mirroring"),
            lambda e: e["ubuntu"].update(mgr_packages="ceph-mgr-mirroring=21.2.0-1noble"),
            lambda e: e["official"].update(cpu_baseline={"arm64": "x86-64-v3"}),
            lambda e: e["official"].update(cpu_baseline={"amd64": "haswell"}),
            lambda e: e["debian"].update(cpu_baseline=["x86-64-v3"]),
            # A published release names the published roles of official and of
            # each other published variant: every baseline role, and an
            # optional role only where its variant publishes it.
            lambda e: e.update(published={"debian": list(releases.ROLES), "ubuntu": list(releases.ROLES)}),
            lambda e: e.update(published={v: [r for r in releases.ROLES if r != "rgw"] for v in releases.VARIANTS}),
            lambda e: e.update(published={v: list(releases.roles(v)) + ["mgr-modules"] for v in releases.VARIANTS}),
            lambda e: e.update(published={v: list(releases.ROLES) + ["essential"] for v in releases.VARIANTS}),
            lambda e: e.update(published={v: ["sha256:" + "1" * 64] for v in releases.VARIANTS}),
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
