import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish

RELEASE = publish.releases.DEFAULT
# The catalogue has no Debian arm64 input for this release.
UNAVAILABLE_RELEASE = "19.2.0"
ALL_COHORTS = {(v, a) for v in publish.VARIANTS for a in publish.ARCHITECTURES}
# Every published role name, longest first, to recognize a role in a tag.
ROLE_NAMES = sorted(set(publish.releases.roles("official")), key=len, reverse=True)
BASELINE = [r for r in publish.releases.ROLES if r != "all"]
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
            "contract_sha256": hashlib.sha256(publish.check.runtime_script().encode()).hexdigest(),
            "functional_sha256": publish.check.functional_sha256(),
            "checker_sha256": hashlib.sha256(Path(publish.check.__file__).read_bytes()).hexdigest()}


def functional_summary(value, status="failed"):
    """An auxiliary functional summary as image/ci.py writes it."""
    return {"schema": 1, "status": status, "gating": False, "runs": {
        "full": {"exit_status": 1 if status == "failed" else 0, "status": status, "outcome": status,
                 "report_sha256": "f" * 64, "topologies": {
                     "mixed": {"status": status, "images": {r: value["images"][r]["image_id"] for r in BASELINE},
                               "scenarios": {"rgw-multisite": status}},
                     "all": {"status": status, "images": {r: value["images"]["all"]["image_id"] for r in BASELINE},
                             "scenarios": {"rgw-multisite": status}}}},
        "mgr-modules": {"exit_status": 0, "status": "passed", "outcome": "passed", "topologies": {
            "mgr-modules": {"status": "passed", "images": {r: value["images"][r]["image_id"]
                                                           for r in ("essential", "client", "cephfs", "mgr-modules")},
                            "scenarios": {"cephfs": "passed"}}}}}}


def candidates(directory, release=RELEASE, cohorts=ALL_COHORTS):
    for variant, architecture in sorted(cohorts):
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
        publish.validate_report(good, "arm64", RELEASE, "official")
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
                publish.validate_report(value, "arm64", RELEASE, "official")

    def test_functional_results_are_not_required_by_the_gate(self):
        value = report()
        value["functional"] = {"mixed": {"status": "failed", "scenarios": {"rgw-multisite": {"status": "failed"}}}}
        publish.validate_report(value, "arm64", RELEASE, "official")
        value = report(); value["functional_sha256"] = "old"
        publish.validate_report(value, "arm64", RELEASE, "official")

    def test_wrong_platform_release_and_checker_block_publication(self):
        for mutation in (lambda v: v["images"]["essential"].update(platform="linux/amd64"),
                         lambda v: v["images"]["essential"]["versions"]["ceph"].update(release="old"),
                         lambda v: v.update(checker_sha256="old"),
                         lambda v: v.update(contract_sha256="old")):
            value = report(); mutation(value)
            with self.assertRaises(publish.PublishError):
                publish.validate_report(value, "arm64", RELEASE, "official")
        # A report for the default release cannot publish another release.
        with self.assertRaises(publish.PublishError):
            publish.validate_report(report(), "arm64", "19.2.5", "official")

    def test_stage_rejects_failed_report_before_any_docker_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = report(); value["status"] = "failed"
            publish.save(root / "check.json", value)
            args = SimpleNamespace(report=root / "check.json", variant="official", architecture="arm64", release=RELEASE)
            with mock.patch.object(publish, "run") as run, self.assertRaises(publish.PublishError):
                publish.stage(args)
            run.assert_not_called()
            # A missing gate report blocks staging, whatever the functional outcome.
            args = SimpleNamespace(report=root / "missing.json", variant="official", architecture="arm64",
                                   release=RELEASE, functional_summary=None)
            with mock.patch.object(publish, "run") as run, self.assertRaises(OSError):
                publish.stage(args)
            run.assert_not_called()
            # A cohort that the catalogue marks unavailable is refused even with a passing report.
            publish.save(root / "check.json", report(UNAVAILABLE_RELEASE))
            args = SimpleNamespace(report=root / "check.json", variant="debian", architecture="arm64",
                                   release=UNAVAILABLE_RELEASE)
            with mock.patch.object(publish, "run") as run, self.assertRaisesRegex(publish.PublishError, "unavailable"):
                publish.stage(args)
            run.assert_not_called()

    def stage(self, root, value, summary_path):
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
            role = next(role for role in ROLE_NAMES if tag.rsplit("-linux-",1)[0].endswith("-"+role))
            return {"digest": digest(publish.active_roles("official").index(role) + 11)}
        args = SimpleNamespace(report=root / "check.json", architecture="arm64", variant="official",
                               release=RELEASE, revision="a" * 40, run_id="123-1", output=root / "candidate.json",
                               functional_summary=summary_path)
        with mock.patch.object(publish, "run", side_effect=run), mock.patch.object(publish, "manifest", side_effect=manifest), \
                mock.patch.object(publish, "verify_image"), mock.patch("sys.stdout"):
            publish.stage(args)
        return calls, json.loads(args.output.read_text())

    def test_stage_tags_tested_ids_and_distinguishes_config_ids_from_manifest_digests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = report(); publish.save(root / "check.json", value)
            calls, saved = self.stage(root, value, None)
            tagged = [c[2] for c in calls if c[:2] == ["docker", "tag"]]
            self.assertEqual(tagged, [value["images"][r]["image_id"] for r in sorted(publish.active_roles("official"))])
            self.assertEqual((saved["status"], saved["gate"], saved["functional"]), ("passed", "quick", {"status": "not_recorded"}))
            self.assertEqual(saved["report_sha256"], hashlib.sha256((root / "check.json").read_bytes()).hexdigest())
            for image in saved["images"].values():
                self.assertEqual(image["config_digest"], image["image_id"])
                self.assertNotEqual(image["digest"], image["image_id"])

    def test_stage_requires_the_check_to_have_requested_every_packaged_mgr_module(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for requested in (["dashboard"], ["telemetry", "volumes"]):
                value = report(); value["images"]["mgr-modules"]["requested_mgr_modules"] = requested
                publish.save(root / "check.json", value)
                with self.subTest(requested=requested), \
                        self.assertRaisesRegex(publish.PublishError, "packaged MGR module"):
                    self.stage(root, value, None)
            value = report(); publish.save(root / "check.json", value)
            with mock.patch.dict(MGR_LABEL, {"io.ceph-testcontainers.mgr-modules": ""}), \
                    self.assertRaisesRegex(publish.PublishError, "packaged modules"):
                self.stage(root, value, None)
            # Only a recorded packaged module that cannot run in the source is exempt.
            cannot_run = "io.ceph-testcontainers.mgr-modules-source-cannot-run"
            for cannot in ("influx absent", "dashboard influx volumes"):
                with self.subTest(cannot=cannot), mock.patch.dict(MGR_LABEL, {cannot_run: cannot}), \
                        self.assertRaisesRegex(publish.PublishError, "must be packaged modules, and not all"):
                    self.stage(root, value, None)
            # Without the exemption the unchecked influx blocks publication.
            with mock.patch.dict(MGR_LABEL, {cannot_run: ""}), \
                    self.assertRaisesRegex(publish.PublishError, "packaged MGR module that can run"):
                self.stage(root, value, None)
            without = {k: v for k, v in MGR_LABEL.items() if k != cannot_run}
            with mock.patch.dict(MGR_LABEL, without, clear=True), \
                    self.assertRaisesRegex(publish.PublishError, "records no source cannot-run"):
                self.stage(root, value, None)

    def test_distributions_publish_no_mgr_modules_role(self):
        value = report(variant="debian")
        self.assertNotIn("mgr-modules", value["images"])
        publish.validate_report(value, "arm64", RELEASE, "debian")
        with self.assertRaises(publish.PublishError):
            publish.validate_report(report(), "arm64", RELEASE, "debian")
        with self.assertRaises(publish.PublishError):
            publish.validate_report(value, "arm64", RELEASE, "official")

    def test_health_checks_the_published_role_tags_by_tag(self):
        published = publish.releases.published_roles(RELEASE, "official")
        self.assertEqual(published, publish.releases.roles("official"))
        tags = []
        def raw(reference):
            tags.append(reference)
            if "@" in reference:
                return {"config": {}}
            return {"manifests": [{"platform": {"os": "linux", "architecture": a}, "digest": digest(1)}
                                  for a in publish.ARCHITECTURES]}
        with mock.patch.object(publish, "raw_manifest", side_effect=raw), mock.patch("sys.stdout"):
            publish.health(SimpleNamespace(releases=[RELEASE]))
        indexes = [tag for tag in tags if "@" not in tag]
        self.assertIn(publish.REGISTRY + ":official-" + RELEASE + "-mgr-modules", indexes)
        self.assertNotIn(publish.REGISTRY + ":debian-" + RELEASE + "-mgr-modules", indexes)
        self.assertEqual(len(indexes), sum(len(publish.releases.published_roles(RELEASE, v)) for v in publish.VARIANTS))
        # A same-tag republication changes the platform digests; the check
        # follows the tag and compares against no recorded digest.
        tags.clear()
        with mock.patch.object(publish, "raw_manifest", side_effect=lambda r: {"config": {}} if "@" in r else {
                "manifests": [{"platform": {"os": "linux", "architecture": a}, "digest": digest(9)}
                              for a in publish.ARCHITECTURES]}), mock.patch("sys.stdout"):
            publish.health(SimpleNamespace(releases=[RELEASE]))
        with self.assertRaises(KeyError):
            publish.releases.published_role(RELEASE, "debian", "mgr-modules")

    def test_a_failing_or_unreadable_functional_result_is_recorded_and_does_not_block_staging(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = report(); publish.save(root / "check.json", value)
            publish.save(root / "functional-summary.json", functional_summary(value))
            _, saved = self.stage(root, value, root / "functional-summary.json")
            functional = saved["functional"]
            self.assertEqual((saved["status"], functional["status"], functional["images_match"]), ("passed", "failed", True))
            self.assertEqual(functional["summary_sha256"],
                             hashlib.sha256((root / "functional-summary.json").read_bytes()).hexdigest())
            self.assertEqual(functional["runs"]["full"]["topologies"]["all"]["scenarios"]["rgw-multisite"], "failed")
            self.assertEqual(functional["runs"]["full"]["report_sha256"], "f" * 64)
            # Functional runs of other images are recorded as such.
            other = functional_summary(value, "passed")
            other["runs"]["full"]["topologies"]["mixed"]["images"]["rgw"] = digest(99)
            publish.save(root / "functional-summary.json", other)
            _, saved = self.stage(root, value, root / "functional-summary.json")
            self.assertEqual((saved["functional"]["status"], saved["functional"]["images_match"]), ("passed", False))
            for content in (None, "not json", "[]"):
                path = root / "broken.json"
                path.unlink(missing_ok=True)
                if content is not None:
                    path.write_text(content)
                with self.subTest(content=content):
                    _, saved = self.stage(root, value, path)
                    self.assertEqual((saved["status"], saved["functional"]["status"]), ("passed", "unreadable"))

    def test_uploaded_config_platform_and_layers_must_match_tested_image(self):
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
            found = publish.collect_candidates(root, "a" * 40, "123-3", RELEASE)
            self.assertEqual({v["run_id"] for v in found.values()}, {"123-1", "123-3"})
            for identity in ("124-1", "123-4", "123-0", "123-01", "123", None, 123):
                with self.subTest(identity=identity):
                    value["run_id"] = identity
                    publish.save(path, value)
                    with self.assertRaises(publish.PublishError):
                        publish.collect_candidates(root, "a" * 40, "123-3", RELEASE)

            value["run_id"] = "123-3"
            publish.save(path, value)
            publish.save(root / "duplicate/candidate.json", value)
            with self.assertRaisesRegex(publish.PublishError, "Duplicate candidate"):
                publish.collect_candidates(root, "a" * 40, "123-3", RELEASE)

    def test_run_identities_reject_malformed_and_nonpositive_attempts(self):
        for identity in ("0-1", "123-0", "123-01", "0123-1", "123--1", "123-1-2", "123", "123-x", None, 123):
            with self.subTest(identity=identity), self.assertRaises(publish.PublishError):
                publish.run_identity(identity)
        self.assertEqual(publish.run_identity("123-12"), ("123", 12))
        self.assertTrue(publish.candidate_run_matches("123-9", "123-10"))
        self.assertFalse(publish.candidate_run_matches("123-10", "123-9"))

    def test_incomplete_wrong_run_and_wrong_revision_candidates_cannot_promote(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); candidates(root)
            self.assertEqual(len(publish.collect_candidates(root, "a" * 40, "123-1", RELEASE)), 6)
            for revision, run_id, release in (("b" * 40, "123-1", RELEASE), ("a" * 40, "124-1", RELEASE),
                                              ("a" * 40, "123-1", "19.2.5")):
                with self.assertRaises(publish.PublishError):
                    publish.collect_candidates(root, revision, run_id, release)
            (root / "official-arm64/candidate.json").unlink()
            args = SimpleNamespace(candidates=root, revision="a" * 40, run_id="123-1", release=RELEASE)
            with mock.patch.object(publish, "run") as run, self.assertRaises(publish.PublishError):
                publish.promote(args)
            run.assert_not_called()

    def test_promotion_uses_only_verified_digests_for_all_role_tags(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); candidates(root / "candidates")
            retried = root / "candidates/official-arm64/candidate.json"
            candidate = json.loads(retried.read_text()); candidate["run_id"] = "123-3"
            publish.save(retried, candidate)
            observed = {}; calls = []
            def run(command):
                calls.append(command)
                tag = command[command.index("--tag") + 1]
                references = command[command.index("--tag") + 2:]
                observed[tag] = references
                return ""
            def manifest(tag):
                references = observed.get(tag)
                return {"digest": references[0].split("@", 1)[1] if references and len(references) == 1 else digest(999)}
            def raw(tag):
                return {"manifests": [{"platform": {"os": "linux", "architecture": architecture}, "digest": reference.split("@", 1)[1]}
                                      for architecture, reference in zip(publish.ARCHITECTURES, observed[tag])]}
            for name, functional in (("ubuntu-arm64", {"status": "failed", "runs": {}}),
                                     ("official-amd64", {"status": "passed", "runs": {}}), ("debian-amd64", "garbage")):
                path = root / "candidates" / name / "candidate.json"
                value = json.loads(path.read_text()); value["functional"] = functional; publish.save(path, value)
            args = SimpleNamespace(candidates=root / "candidates", revision="a" * 40, run_id="123-3", release=RELEASE,
                                   output=root / "promotion.json")
            with mock.patch.object(publish, "run", side_effect=run), mock.patch.object(publish, "manifest", side_effect=manifest), \
                    mock.patch.object(publish, "raw_manifest", side_effect=raw), mock.patch.object(publish, "verify_image") as verify, \
                    mock.patch("sys.stdout"):
                publish.promote(args)
            # Official publishes mgr-modules too: 7 roles, the distributions 6.
            self.assertEqual(verify.call_count, 38)
            self.assertEqual(len(calls), 57)
            self.assertTrue(all(all('@sha256:' in ref for ref in refs) for refs in observed.values()))
            saved = json.loads(args.output.read_text())
            self.assertEqual((saved["status"], len(saved["platforms"]), len(saved["indexes"])), ("passed", 38, 19))
            self.assertEqual(saved["run_id"], "123-3")
            self.assertEqual(saved["candidate_runs"]["official"], {"amd64": "123-1", "arm64": "123-3"})
            self.assertIn(publish.release_tag(RELEASE, "official", "mgr-modules"), saved["indexes"])
            self.assertNotIn(publish.release_tag(RELEASE, "debian", "mgr-modules"), saved["indexes"])
            # A failing functional outcome promotes and is carried into the receipt.
            self.assertEqual(saved["functional"]["ubuntu"]["arm64"]["status"], "failed")
            self.assertEqual(saved["functional"]["official"]["amd64"]["status"], "passed")
            self.assertEqual(saved["functional"]["debian"]["amd64"], {"status": "not_recorded"})
            self.assertEqual(saved["images"]["official"]["amd64"]["essential"],
                             saved["platforms"][publish.release_tag(RELEASE, "official", "essential", "amd64")]["digest"])


    def test_a_failed_promotion_step_keeps_the_verified_steps_and_never_passes(self):
        # A platform tag that names another digest after its write, an index
        # with a foreign or an extra child: each stops the promotion with
        # every earlier verified step checkpointed and no passed receipt.
        platform = publish.release_tag(RELEASE, "official", "client", "arm64")
        index = publish.release_tag(RELEASE, "official", "client")
        for name, wrong_tag, wrong in (("platform", platform, "digest"), ("index", index, "foreign"),
                                       ("index", index, "extra")):
            with self.subTest(step=name, wrong=wrong), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); candidates(root / "candidates")
                observed = {}
                def run(command):
                    observed[command[command.index("--tag") + 1]] = command[command.index("--tag") + 2:]
                    return ""
                def manifest(tag):
                    refs = observed.get(tag)
                    if tag == wrong_tag and wrong == "digest":
                        return {"digest": digest(999)}
                    return {"digest": refs[0].split("@", 1)[1] if refs and len(refs) == 1 else digest(999)}
                def raw(tag):
                    children = [{"platform": {"os": "linux", "architecture": a}, "digest": ref.split("@", 1)[1]}
                                for a, ref in zip(publish.ARCHITECTURES, observed[tag])]
                    if tag == wrong_tag and wrong == "foreign":
                        children[0]["digest"] = digest(997)
                    if tag == wrong_tag and wrong == "extra":
                        children.append({"platform": {"os": "linux", "architecture": "amd64"}, "digest": digest(998)})
                    return {"manifests": children}
                args = SimpleNamespace(candidates=root / "candidates", revision="a" * 40, run_id="123-1",
                                       release=RELEASE, output=root / "promotion.json")
                with mock.patch.object(publish, "run", side_effect=run), \
                        mock.patch.object(publish, "manifest", side_effect=manifest), \
                        mock.patch.object(publish, "raw_manifest", side_effect=raw), \
                        mock.patch.object(publish, "previous_manifest", return_value=None), \
                        mock.patch.object(publish, "verify_image"), mock.patch("sys.stdout"), \
                        self.assertRaises(publish.PublishError):
                    publish.promote(args)
                saved = json.loads(args.output.read_text())
                self.assertEqual(saved["status"], "promoting")
                self.assertNotIn("finished_at", saved)
                self.assertNotIn("images", saved)
                if name == "platform":
                    # Every platform written before the wrong one is recorded; it is not.
                    self.assertNotIn(platform, saved["platforms"])
                    self.assertEqual(set(saved["platforms"]), set(observed) - {platform})
                    self.assertEqual(saved["indexes"], {})
                else:
                    self.assertEqual(len(saved["platforms"]), 38)
                    self.assertNotIn(index, saved["indexes"])
                    self.assertEqual(set(saved["indexes"]), {tag for tag in observed if tag not in saved["platforms"]}
                                     - {index})

    def test_first_publication_of_a_release_has_no_previous_tags(self):
        with mock.patch.object(publish, "manifest", side_effect=publish.PublishError("ERROR: ghcr.io/x: not found")):
            self.assertIsNone(publish.previous_manifest("ghcr.io/x"))
        with mock.patch.object(publish, "manifest", side_effect=publish.PublishError("unauthorized")), \
                self.assertRaises(publish.PublishError):
            publish.previous_manifest("ghcr.io/x")
        self.assertEqual(publish.release_tag("19.2.5", "ubuntu", "essential", "arm64"),
                         publish.REGISTRY + ":ubuntu-19.2.5-essential-linux-arm64")


    def test_health_reports_release_tags_whose_platform_images_were_deleted(self):
        present = {publish.REGISTRY + "@" + digest(n) for n in (1, 2)}
        indexes = {publish.releases.published_role(RELEASE,v,r) for v in publish.VARIANTS
                   for r in publish.releases.published_roles(RELEASE,v)}
        def raw(reference):
            if reference not in indexes:
                if reference not in present:
                    raise publish.PublishError("ERROR: " + reference + ": not found")
                return {"config": {}}
            return {"manifests": [{"platform": {"os": "linux", "architecture": "amd64"}, "digest": digest(1)},
                                  {"platform": {"os": "linux", "architecture": "arm64"}, "digest": digest(2)}]}
        args = SimpleNamespace(releases=[RELEASE])
        with mock.patch.object(publish, "raw_manifest", side_effect=raw), \
                mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            publish.health(args)
        present.discard(publish.REGISTRY + "@" + digest(2))
        with mock.patch.object(publish, "raw_manifest", side_effect=raw), mock.patch("sys.stdout"), \
                mock.patch("sys.stderr") as stderr, self.assertRaises(publish.PublishError):
            publish.health(args)
        self.assertIn("linux/arm64 image", "".join(str(call) for call in stderr.write.call_args_list))

    def test_only_available_catalogued_cohorts_are_required_for_promotion(self):
        expected = publish.releases.cohorts(UNAVAILABLE_RELEASE)
        self.assertEqual(expected, ALL_COHORTS - {("debian", "arm64")})
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); candidates(root, UNAVAILABLE_RELEASE)
            # A candidate for an unavailable cohort is foreign, not an extra child.
            with self.assertRaises(publish.PublishError):
                publish.collect_candidates(root, "a" * 40, "123-1", UNAVAILABLE_RELEASE)
            (root / "debian-arm64/candidate.json").unlink()
            self.assertEqual(set(publish.collect_candidates(root, "a" * 40, "123-1", UNAVAILABLE_RELEASE)), expected)
            # A failed available cohort cannot be omitted to make the release publish.
            (root / "official-arm64/candidate.json").unlink()
            with self.assertRaises(publish.PublishError):
                publish.collect_candidates(root, "a" * 40, "123-1", UNAVAILABLE_RELEASE)

    def test_promotion_without_an_unavailable_child_and_its_health(self):
        cohorts = publish.releases.cohorts(UNAVAILABLE_RELEASE)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); candidates(root / "candidates", UNAVAILABLE_RELEASE, cohorts)
            observed = {}
            def run(command):
                tag = command[command.index("--tag") + 1]
                observed[tag] = command[command.index("--tag") + 2:]
                return ""
            def manifest(tag):
                refs = observed.get(tag)
                return {"digest": refs[0].split("@", 1)[1] if refs and len(refs) == 1 else digest(999)}
            def raw(tag):
                variant = next(v for v in publish.VARIANTS if ":" + v + "-" in tag)
                architectures = [a for a in publish.ARCHITECTURES if (variant, a) in cohorts]
                return {"manifests": [{"platform": {"os": "linux", "architecture": a}, "digest": ref.split("@", 1)[1]}
                                      for a, ref in zip(architectures, observed[tag])]}
            args = SimpleNamespace(candidates=root / "candidates", revision="a" * 40, run_id="123-1",
                                   release=UNAVAILABLE_RELEASE, output=root / "promotion.json")
            with mock.patch.object(publish, "run", side_effect=run), mock.patch.object(publish, "manifest", side_effect=manifest), \
                    mock.patch.object(publish, "raw_manifest", side_effect=raw), mock.patch.object(publish, "verify_image") as verify:
                publish.promote(args)
            self.assertEqual(verify.call_count, 32)
            debian = publish.release_tag(UNAVAILABLE_RELEASE, "debian", "essential")
            self.assertEqual(len(observed[debian]), 1)
            self.assertNotIn(publish.release_tag(UNAVAILABLE_RELEASE, "debian", "essential", "arm64"), observed)
            saved = json.loads(args.output.read_text())
            self.assertEqual((len(saved["platforms"]), len(saved["indexes"])), (32, 19))
            with mock.patch.object(publish, "check_tags") as checked:
                publish.health(SimpleNamespace(promotion=args.output))
            tags, architectures, identities = checked.call_args.args
            self.assertEqual(len(tags), 19)
            self.assertEqual(architectures[debian], ["amd64"])
            self.assertEqual(architectures[publish.release_tag(UNAVAILABLE_RELEASE, "ubuntu", "all")], ["amd64", "arm64"])
            self.assertEqual(identities[debian], {("linux", "amd64"): saved["images"]["debian"]["amd64"]["essential"]})
            # A receipt that claims the unavailable child is refused before any registry read.
            saved["images"]["debian"]["arm64"] = saved["images"]["debian"]["amd64"]
            publish.save(args.output, saved)
            with mock.patch.object(publish, "check_tags") as checked, self.assertRaises(publish.PublishError):
                publish.health(SimpleNamespace(promotion=args.output))
            checked.assert_not_called()

    def test_single_platform_health_still_refuses_extra_missing_or_foreign_children(self):
        tag = publish.release_tag(UNAVAILABLE_RELEASE, "debian", "all")
        child = publish.REGISTRY + "@" + digest(1)
        index = {"manifests": [{"platform": {"os": "linux", "architecture": "amd64"}, "digest": digest(1)}]}
        def raw(reference):
            if reference == tag:
                return index
            if reference == child:
                return {"config": {}}
            raise publish.PublishError("manifest unknown")
        with mock.patch.object(publish, "raw_manifest", side_effect=raw), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            publish.check_tags([tag], {tag: ["amd64"]})
            with self.assertRaises(publish.PublishError):
                publish.check_tags([tag], {tag: ["amd64"]}, {tag: {("linux", "amd64"): digest(99)}})
            index["manifests"].append({"platform": {"os": "linux", "architecture": "arm64"}, "digest": digest(2)})
            with self.assertRaises(publish.PublishError):
                publish.check_tags([tag], {tag: ["amd64"]})
            index["manifests"] = [{"platform": {"os": "linux", "architecture": "amd64"}, "digest": digest(2)}]
            with self.assertRaises(publish.PublishError):
                publish.check_tags([tag], {tag: ["amd64"]})
