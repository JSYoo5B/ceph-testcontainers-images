import copy
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from ci import publish

RELEASE = publish.releases.DEFAULT
# The catalogue has no Debian arm64 input for this release.
UNAVAILABLE_RELEASE = "19.2.0"
MGR_LABEL = {"io.ceph-testcontainers.mgr-modules": "dashboard influx volumes",
             "io.ceph-testcontainers.mgr-modules-source-cannot-run": "influx"}


def digest(number):
    return "sha256:" + ("%064x" % number)


def report(release=RELEASE, variant="official"):
    """A passing image requirement (quick) report: the publication gate."""
    images = {role: {"image_id": digest(n + 1), "status": "passed", "platform": "linux/arm64",
                     "cleanup": {"status": "passed"}, "versions": {"ceph": {"release": release}}}
              for n, role in enumerate(publish.active_roles(variant))}
    if "mgr-modules" in images:
        images["mgr-modules"]["requested_mgr_modules"] = ["dashboard", "telemetry", "volumes"]
    return {"status": "passed", "level": "quick", "preflight": "passed", "scenarios": "not_requested",
            "contract": "roles", "images": images, "functional": {},
            "contract_sha256": hashlib.sha256(publish.role_check.runtime_script().encode()).hexdigest(),
            "functional_sha256": publish.role_check.functional_sha256(),
            "checker_sha256": hashlib.sha256(Path(publish.role_check.__file__).read_bytes()).hexdigest()}


def candidates(directory, release=RELEASE, variant="official", architectures=publish.ARCHITECTURES):
    for architecture in architectures:
        value = {"status": "passed", "release": release, "variant": variant, "architecture": architecture,
                 "revision": "a" * 40, "run_id": "123-1", "contract": "roles", "images": {
                     role: {"role": role, "architecture": architecture, "image_id": digest(n + 1),
                            "config_digest": digest(n + 1), "digest": digest(n + 11),
                            "rootfs_diff_ids": [digest(100)]}
                     for n, role in enumerate(publish.active_roles(variant))}}
        publish.save(directory / (variant + "-" + architecture) / "candidate.json", value)


class PublicationTests(unittest.TestCase):
    def test_only_a_passing_requirement_check_gates_publication(self):
        good = report()
        publish.validate_reports([good], "arm64", RELEASE, "official")
        bad = []
        for status in ("failed", "running"):
            value = copy.deepcopy(good); value["status"] = status; bad.append(value)
        # A full or scoped functional report is not the gate.
        for level in ("full", "functional-selected"):
            value = copy.deepcopy(good); value["level"] = level; bad.append(value)
        value = copy.deepcopy(good); value["preflight"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); del value["images"]["rgw"]; bad.append(value)
        value = copy.deepcopy(good); value["images"]["client"]["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); value["images"]["essential"]["cleanup"]["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); value["contract"] = "other"; bad.append(value)
        # The official variant publishes mgr-modules, checked for its modules.
        value = copy.deepcopy(good); del value["images"]["mgr-modules"]; bad.append(value)
        value = copy.deepcopy(good); value["images"]["mgr-modules"]["requested_mgr_modules"] = []; bad.append(value)
        value = copy.deepcopy(good); del value["images"]["mgr-modules"]["requested_mgr_modules"]; bad.append(value)
        for value in bad:
            with self.subTest(report=value), self.assertRaises(publish.PublishError):
                publish.validate_reports([value], "arm64", RELEASE, "official")

    def test_the_reports_of_the_roles_cover_the_contract_exactly_once(self):
        whole = report()
        parts = [dict(copy.deepcopy(whole), images={role: image}) for role, image in whole["images"].items()]
        self.assertEqual(publish.validate_reports(parts, "arm64", RELEASE, "official"), whole["images"])
        failed = copy.deepcopy(parts); failed[2]["status"] = "failed"
        for bad in ([], parts[1:], parts + parts[:1], failed, parts + [dict(whole, images={})]):
            with self.subTest(reports=len(bad)), self.assertRaises(publish.PublishError):
                publish.validate_reports(bad, "arm64", RELEASE, "official")

    def test_functional_results_are_not_required_by_the_gate(self):
        value = report()
        value["functional"] = {"mixed": {"status": "failed", "scenarios": {"rgw-multisite": {"status": "failed"}}}}
        publish.validate_reports([value], "arm64", RELEASE, "official")
        value = report(); value["functional_sha256"] = "old"
        publish.validate_reports([value], "arm64", RELEASE, "official")

    def test_wrong_platform_release_and_checker_block_publication(self):
        for mutation in (lambda v: v["images"]["essential"].update(platform="linux/amd64"),
                         lambda v: v["images"]["essential"]["versions"]["ceph"].update(release="old"),
                         lambda v: v.update(checker_sha256="old"),
                         lambda v: v.update(contract_sha256="old")):
            value = report(); mutation(value)
            with self.assertRaises(publish.PublishError):
                publish.validate_reports([value], "arm64", RELEASE, "official")
        # A report for the default release cannot publish another release.
        with self.assertRaises(publish.PublishError):
            publish.validate_reports([report()], "arm64", "19.2.5", "official")

    def test_stage_rejects_failed_report_before_any_docker_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = report(); value["status"] = "failed"
            publish.save(root / "check-report.json", value)
            args = SimpleNamespace(reports=root, variant="official", architecture="arm64", release=RELEASE)
            with mock.patch.object(publish, "run") as run, self.assertRaises(publish.PublishError):
                publish.stage(args)
            run.assert_not_called()
            # A missing gate report blocks staging.
            args = SimpleNamespace(reports=root / "missing", variant="official", architecture="arm64",
                                   release=RELEASE)
            with mock.patch.object(publish, "run") as run, self.assertRaisesRegex(publish.PublishError, "All contract images"):
                publish.stage(args)
            run.assert_not_called()
            # A cohort that the catalogue marks unavailable is refused even with a passing report.
            publish.save(root / "check-report.json", report(UNAVAILABLE_RELEASE))
            args = SimpleNamespace(reports=root, variant="debian-12", architecture="arm64",
                                   release=UNAVAILABLE_RELEASE)
            with mock.patch.object(publish, "run") as run, self.assertRaisesRegex(publish.PublishError, "unavailable"):
                publish.stage(args)
            run.assert_not_called()

    def stage(self, root, value):
        local = {i["image_id"]: {"Id": i["image_id"], "Os": "linux", "Architecture": "arm64",
                 "Config": {"Labels": dict({"io.ceph-testcontainers.role": role},
                                           **(MGR_LABEL if role == "mgr-modules" else {}))},
                 "RootFS": {"Layers": [digest(100)]}}
                 for role, i in value["images"].items()}
        calls = []
        def run(command):
            calls.append(command)
            if command[:3] == ["docker", "image", "inspect"]:
                return json.dumps([local[command[-1]]])
            return ""
        def manifest(tag):
            role = next(role for role in publish.active_roles("official") if tag == publish.staged(role) + ":arm64")
            return {"digest": digest(publish.active_roles("official").index(role) + 11)}
        args = SimpleNamespace(reports=root, architecture="arm64", variant="official",
                               release=RELEASE, revision="a" * 40, run_id="123-1", output=root / "candidate.json")
        with mock.patch.object(publish, "run", side_effect=run), mock.patch.object(publish, "manifest", side_effect=manifest), \
                mock.patch.object(publish, "verify_image"), mock.patch.object(publish.registry, "local") as storage, \
                mock.patch("sys.stdout"):
            publish.stage(args)
        storage.assert_called_once_with(root / "registry")
        return calls, json.loads(args.output.read_text())

    def test_stage_tags_tested_ids_and_distinguishes_config_ids_from_manifest_digests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = report(); publish.save(root / "check-report.json", value)
            calls, saved = self.stage(root, value)
            tagged = [c[2] for c in calls if c[:2] == ["docker", "tag"]]
            self.assertEqual(tagged, [value["images"][r]["image_id"] for r in sorted(publish.active_roles("official"))])
            # The images under test stay in the registry on the runner.
            pushed = [c[2] for c in calls if c[:2] == ["docker", "push"]]
            self.assertEqual(pushed, ["localhost:5000/ceph-testcontainers-" + role + ":arm64"
                                      for role in sorted(publish.active_roles("official"))])
            self.assertEqual((saved["status"], saved["gate"]), ("passed", "quick"))
            self.assertEqual(saved["reports"], {"check-report.json": hashlib.sha256(
                (root / "check-report.json").read_bytes()).hexdigest()})
            for image in saved["images"].values():
                self.assertEqual(image["config_digest"], image["image_id"])
                self.assertNotEqual(image["digest"], image["image_id"])

    def test_stage_requires_the_check_to_have_requested_every_packaged_mgr_module(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for requested in (["dashboard"], ["telemetry", "volumes"]):
                value = report(); value["images"]["mgr-modules"]["requested_mgr_modules"] = requested
                publish.save(root / "check-report.json", value)
                with self.subTest(requested=requested), \
                        self.assertRaisesRegex(publish.PublishError, "packaged MGR module"):
                    self.stage(root, value)
            value = report(); publish.save(root / "check-report.json", value)
            with mock.patch.dict(MGR_LABEL, {"io.ceph-testcontainers.mgr-modules": ""}), \
                    self.assertRaisesRegex(publish.PublishError, "packaged modules"):
                self.stage(root, value)
            # Only a recorded packaged module that cannot run in the source is exempt.
            cannot_run = "io.ceph-testcontainers.mgr-modules-source-cannot-run"
            for cannot in ("influx absent", "dashboard influx volumes"):
                with self.subTest(cannot=cannot), mock.patch.dict(MGR_LABEL, {cannot_run: cannot}), \
                        self.assertRaisesRegex(publish.PublishError, "must be packaged modules, and not all"):
                    self.stage(root, value)
            # Without the exemption the unchecked influx blocks publication.
            with mock.patch.dict(MGR_LABEL, {cannot_run: ""}), \
                    self.assertRaisesRegex(publish.PublishError, "packaged MGR module that can run"):
                self.stage(root, value)
            without = {k: v for k, v in MGR_LABEL.items() if k != cannot_run}
            with mock.patch.dict(MGR_LABEL, without, clear=True), \
                    self.assertRaisesRegex(publish.PublishError, "records no source cannot-run"):
                self.stage(root, value)

    def test_distributions_publish_no_mgr_modules_role(self):
        value = report(variant="debian-12")
        self.assertNotIn("mgr-modules", value["images"])
        publish.validate_reports([value], "arm64", RELEASE, "debian-12")
        with self.assertRaises(publish.PublishError):
            publish.validate_reports([report()], "arm64", RELEASE, "debian-12")
        with self.assertRaises(publish.PublishError):
            publish.validate_reports([value], "arm64", RELEASE, "official")

    def test_health_checks_the_published_role_tags(self):
        with mock.patch.object(publish, "check_tags") as checked:
            publish.health(SimpleNamespace(releases=[RELEASE, "18.2.8"]))
        tags = checked.call_args.args[0]
        self.assertEqual(tags["ghcr.io/jsyoo5b/ceph-testcontainers-mgr-modules:official-" + RELEASE], ("amd64", "arm64"))
        # The tags without an OS version stay checked, on the platforms they have.
        self.assertEqual(tags["ghcr.io/jsyoo5b/ceph-testcontainers-all:debian-18.2.8"], ("amd64",))
        self.assertNotIn("ghcr.io/jsyoo5b/ceph-testcontainers-mgr-modules:debian-" + RELEASE, tags)
        self.assertEqual(len(tags), sum(len(publish.releases.published_roles(r, v)) for r in (RELEASE, "18.2.8")
                                        for v in publish.releases.published_architectures(r)))

    def test_staged_config_platform_and_layers_must_match_tested_image(self):
        entry = {"digest": digest(11), "config_digest": digest(1), "architecture": "arm64",
                 "role": "essential", "rootfs_diff_ids": [digest(100)]}
        image = {"os": "linux", "architecture": "arm64", "rootfs": {"diff_ids": [digest(100)]},
                 "config": {"Labels": {"io.ceph-testcontainers.role": "essential"}}}
        with mock.patch.object(publish, "raw_manifest", return_value={"config": {"digest": digest(1)}}), \
                mock.patch.object(publish, "run", return_value=json.dumps(image)):
            publish.verify_image(entry)
        for field, replacement in (("architecture", "amd64"), ("rootfs", {"diff_ids": [digest(101)]})):
            wrong = dict(image, **{field: replacement})
            with mock.patch.object(publish, "raw_manifest", return_value={"config": {"digest": digest(1)}}), \
                    mock.patch.object(publish, "run", return_value=json.dumps(wrong)), self.assertRaises(publish.PublishError):
                publish.verify_image(entry)
        with mock.patch.object(publish, "raw_manifest", return_value={"config": {"digest": digest(2)}}), \
                mock.patch.object(publish, "run") as run, self.assertRaises(publish.PublishError):
            publish.verify_image(entry)
        run.assert_not_called()

    def test_retry_accepts_only_current_or_earlier_attempts_of_the_same_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            candidates(root)
            path = root / "official-arm64/candidate.json"
            value = json.loads(path.read_text())
            value["run_id"] = "123-3"
            publish.save(path, value)
            found = publish.collect_candidates(root, "a" * 40, "123-3", RELEASE, "official")
            self.assertEqual({v["run_id"] for v in found.values()}, {"123-1", "123-3"})
            for identity in ("124-1", "123-4", "123-0", "123-01", "123", None, 123):
                with self.subTest(identity=identity):
                    value["run_id"] = identity
                    publish.save(path, value)
                    with self.assertRaises(publish.PublishError):
                        publish.collect_candidates(root, "a" * 40, "123-3", RELEASE, "official")

            value["run_id"] = "123-3"
            publish.save(path, value)
            publish.save(root / "duplicate/candidate.json", value)
            with self.assertRaisesRegex(publish.PublishError, "Duplicate candidate"):
                publish.collect_candidates(root, "a" * 40, "123-3", RELEASE, "official")

    def test_run_identities_reject_malformed_and_nonpositive_attempts(self):
        for identity in ("0-1", "123-0", "123-01", "0123-1", "123--1", "123-1-2", "123", "123-x", None, 123):
            with self.subTest(identity=identity), self.assertRaises(publish.PublishError):
                publish.run_identity(identity)
        self.assertEqual(publish.run_identity("123-12"), ("123", 12))
        self.assertTrue(publish.candidate_run_matches("123-9", "123-10"))
        self.assertFalse(publish.candidate_run_matches("123-10", "123-9"))

    def test_incomplete_wrong_run_and_wrong_revision_candidates_cannot_be_published(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); candidates(root)
            self.assertEqual(len(publish.collect_candidates(root, "a" * 40, "123-1", RELEASE, "official")), 2)
            for revision, run_id, release, variant in (
                    ("b" * 40, "123-1", RELEASE, "official"), ("a" * 40, "124-1", RELEASE, "official"),
                    ("a" * 40, "123-1", "19.2.5", "official"), ("a" * 40, "123-1", RELEASE, "debian-12")):
                with self.assertRaises(publish.PublishError):
                    publish.collect_candidates(root, revision, run_id, release, variant)
            (root / "official-arm64/candidate.json").unlink()
            args = SimpleNamespace(candidates=root, revision="a" * 40, run_id="123-1", subject="official-" + RELEASE)
            with mock.patch.object(publish, "run") as run, self.assertRaises(publish.PublishError):
                publish.publish(args)
            run.assert_not_called()

    def test_only_available_catalogued_cohorts_are_required_for_publication(self):
        def collect():
            return publish.collect_candidates(root, "a" * 40, "123-1", UNAVAILABLE_RELEASE, "debian-12")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); candidates(root, UNAVAILABLE_RELEASE, "debian-12")
            # A candidate for an unavailable cohort is foreign, not an extra child.
            with self.assertRaises(publish.PublishError):
                collect()
            (root / "debian-12-arm64/candidate.json").unlink()
            self.assertEqual(set(collect()), {("debian-12", "amd64")})
            # A failed available cohort cannot be omitted to make the base publish.
            (root / "debian-12-amd64/candidate.json").unlink()
            with self.assertRaises(publish.PublishError):
                collect()
            # A base without any input has nothing to publish.
            with self.assertRaisesRegex(publish.PublishError, "no debian-12 inputs"):
                publish.collect_candidates(root, "a" * 40, "123-1", "18.2.0", "debian-12")


if __name__ == "__main__":
    unittest.main()
