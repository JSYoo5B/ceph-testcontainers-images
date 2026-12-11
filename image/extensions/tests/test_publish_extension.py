import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import publish


def digest(number):
    return "sha256:" + ("%064x" % number)


def quick_checks(extension):
    return [{"name": name, "status": "passed"} for name in publish.extensions().QUICK_CHECKS[extension]]


def extension_report(architecture="arm64"):
    targets = {reference: {"status": "passed", "cleanup": {"status": "passed", "leftovers": []}}
               for reference in publish.extension_targets("netem")}
    return {"status": "passed", "level": "functional", "extension": "netem", "contract": "1",
            "checker_sha256": publish.extensions().checker_sha256(),
            "image": {"image_id": digest(50), "status": "passed", "platform": "linux/" + architecture,
                      "cleanup": {"status": "passed"}, "checks": quick_checks("netem"),
                      "labels": {"io.ceph-testcontainers.extension": "netem",
                                 "io.ceph-testcontainers.extension.contract": "1"}},
            "kernel": {"status": "passed", "kernel": "6.8.0", "cleanup": {"status": "passed"}},
            "environment": {"OperatingSystem": "Ubuntu 24.04"}, "targets": targets,
            "selectors": {profile: copy.deepcopy(targets) for profile in publish.extensions().netem.SELECTORS},
            "rate": {"status": "passed", "scope": "functional", "targets": copy.deepcopy(targets)},
            "packet_faults": {"status": "passed", "scope": "functional", "targets": copy.deepcopy(targets)}}


def extension_candidates(directory, architectures=publish.ARCHITECTURES, run_id="123-1", extension="netem"):
    for n, architecture in enumerate(architectures):
        publish.save(directory / (extension + "-" + architecture) / "extension-candidate.json", {
            "status": "passed", "extension": extension, "architecture": architecture, "revision": "a" * 40,
            "run_id": run_id, "image": {"extension": extension, "architecture": architecture, "image_id": digest(60 + n),
                                        "config_digest": digest(60 + n), "digest": digest(70 + n),
                                        "rootfs_diff_ids": [digest(100)]}})



def blockio_report(architecture="amd64"):
    return {"status": "passed", "level": "quick", "extension": "blockio", "contract": "1",
            "checker_sha256": publish.extensions().checker_sha256(), "targets": {},
            "image": {"image_id": digest(50), "status": "passed", "platform": "linux/" + architecture,
                      "cleanup": {"status": "passed"},
                      "checks": quick_checks("blockio"),
                      "versions": {"python3": "Python 3.11.2"},
                      "labels": {"io.ceph-testcontainers.extension": "blockio",
                                 "io.ceph-testcontainers.extension.contract": "1"}}}


def clock_report(architecture="amd64"):
    sha = "f" * 64
    targets = {reference: {"status": "passed", "cleanup": {"status": "passed", "leftovers": []},
                           "helper_image_id": digest(50), "platform": "linux/" + architecture,
                           "interposer_sha256": sha, "problems": [],
                           "samples": [{"name": "reference"}, {"name": "+0"}, {"name": "+3600"}]}
               for reference in publish.extension_targets("clock")}
    return {"status": "passed", "level": "quick", "extension": "clock", "contract": "1",
            "checker_sha256": publish.extensions().checker_sha256(), "targets": targets,
            "image": {"image_id": digest(50), "status": "passed", "platform": "linux/" + architecture,
                      "cleanup": {"status": "passed"}, "checks": quick_checks("clock"),
                      "versions": {"libfaketime": "v0.9.12 " + "3" * 40, "interposer_sha256": sha,
                                   "glibc_required": "GLIBC_2.34"},
                      "labels": {"io.ceph-testcontainers.extension": "clock",
                                 "io.ceph-testcontainers.extension.contract": "1"}}}


def promote_with_fake_registry(test, root, extension):
    """Promote the candidates below root/candidates against a fake registry;
    returns the tags written and the references each points to."""
    observed = {}
    def run(command):
        observed[command[command.index("--tag") + 1]] = command[command.index("--tag") + 2:]
        return ""
    def manifest(tag):
        references = observed.get(tag)
        return {"digest": references[0].split("@", 1)[1] if references and len(references) == 1 else digest(999)}
    def raw(tag):
        return {"manifests": [{"platform": {"os": "linux", "architecture": architecture},
                               "digest": reference.split("@", 1)[1]}
                              for architecture, reference in zip(publish.ARCHITECTURES, observed[tag])]}
    args = SimpleNamespace(extension=extension, candidates=root / "candidates", revision="a" * 40, run_id="123-1",
                           output=root / "promotion.json", github_output=root / "outputs")
    with mock.patch.object(publish, "run", side_effect=run), mock.patch.object(publish, "manifest", side_effect=manifest), \
            mock.patch.object(publish, "raw_manifest", side_effect=raw), \
            mock.patch.object(publish, "previous_manifest", return_value=None), \
            mock.patch.object(publish, "verify_image") as verify, mock.patch("sys.stdout"):
        publish.promote_extension(args)
    test.assertEqual(verify.call_count, 2)
    return observed, args


class BlockioPublicationTests(unittest.TestCase):

    def test_a_passing_quick_report_is_the_blockio_gate(self):
        good = blockio_report()
        publish.validate_extension_report(good, "blockio", "amd64")
        self.assertEqual(publish.extension_targets("blockio"), set())
        bad = []
        value = copy.deepcopy(good); value["level"] = "functional"; bad.append(value)
        value = copy.deepcopy(good); value["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); value["contract"] = "2"; bad.append(value)
        value = copy.deepcopy(good); value["checker_sha256"] = "0" * 64; bad.append(value)
        value = copy.deepcopy(good); value["image"]["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); value["image"]["cleanup"]["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); value["image"]["labels"]["io.ceph-testcontainers.extension"] = "netem"; bad.append(value)
        value = copy.deepcopy(good); value["image"]["checks"] = []; bad.append(value)
        value = copy.deepcopy(good); value["image"]["checks"][1]["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good)
        value["targets"] = {"quay.io/ceph/ceph:v20.2.4": {"status": "passed", "cleanup": {"status": "passed"}}}
        bad.append(value)
        for value in bad:
            with self.subTest(value=value), self.assertRaises(publish.PublishError):
                publish.validate_extension_report(value, "blockio", "amd64")
        with self.assertRaises(publish.PublishError):
            publish.validate_extension_report(good, "blockio", "arm64")
        # A quick report is never the gate of a functionally gated helper.
        for extension in ("netem", "capture"):
            value = copy.deepcopy(good); value["extension"] = extension
            value["image"]["labels"]["io.ceph-testcontainers.extension"] = extension
            with self.subTest(extension=extension), self.assertRaises(publish.PublishError):
                publish.validate_extension_report(value, extension, "amd64")

    def test_every_published_gate_requires_each_contract_check_once(self):
        reports = {"blockio": (blockio_report(), "amd64"), "netem": (extension_report(), "arm64"),
                   "clock": (clock_report(), "amd64")}
        for extension, (good, architecture) in reports.items():
            publish.validate_extension_report(good, extension, architecture)
            names = publish.extensions().QUICK_CHECKS[extension]
            for dropped in names:
                value = copy.deepcopy(good)
                value["image"]["checks"] = [entry for entry in value["image"]["checks"] if entry["name"] != dropped]
                with self.subTest(extension=extension, dropped=dropped), \
                        self.assertRaisesRegex(publish.PublishError, "recorded once: " + re.escape(dropped) + "$"):
                    publish.validate_extension_report(value, extension, architecture)
            value = copy.deepcopy(good); value["image"]["checks"].append({"name": names[0], "status": "passed"})
            with self.subTest(extension=extension, repeated=names[0]), self.assertRaises(publish.PublishError):
                publish.validate_extension_report(value, extension, architecture)

    def test_stage_extension_refuses_a_blockio_report_without_one_contract_check(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = blockio_report()
            value["image"]["checks"] = [entry for entry in value["image"]["checks"] if entry["name"] != "cli:dmsetup"]
            publish.save(root / "report.json", value)
            args = SimpleNamespace(report=root / "report.json", extension="blockio", architecture="amd64",
                                   revision="a" * 40, run_id="123-1", output=root / "candidate.json")
            with mock.patch.object(publish, "run") as run, \
                    self.assertRaisesRegex(publish.PublishError, "cli:dmsetup"):
                publish.stage_extension(args)
            run.assert_not_called()

    def test_stage_extension_uploads_the_quick_checked_blockio_helper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); publish.save(root / "blockio" / "extension-report.json", blockio_report())
            local = {"Id": digest(50), "Os": "linux", "Architecture": "amd64", "RootFS": {"Layers": [digest(100)]},
                     "Config": {"Labels": {"io.ceph-testcontainers.extension": "blockio"}}}
            calls = []
            def run(command):
                calls.append(command)
                return json.dumps([local]) if command[:3] == ["docker", "image", "inspect"] else ""
            args = SimpleNamespace(report=root / "blockio" / "extension-report.json", extension="blockio",
                                   architecture="amd64", revision="a" * 40, run_id="123-1",
                                   output=root / "candidate" / "extension-candidate.json")
            with mock.patch.object(publish, "run", side_effect=run), \
                    mock.patch.object(publish, "manifest", return_value={"digest": digest(70)}), \
                    mock.patch.object(publish, "verify_image") as verify, mock.patch("sys.stdout"):
                publish.stage_extension(args)
            self.assertIn(["docker", "tag", digest(50), publish.REGISTRY + ":ci-123-1-extension-blockio-v1-linux-amd64"],
                          calls)
            saved = json.loads(args.output.read_text())
            self.assertEqual((saved["status"], saved["extension"], saved["gate"], saved["targets"], saved["image"]["digest"]),
                             ("passed", "blockio", "quick", [], digest(70)))
            self.assertEqual(verify.call_args.args[0]["extension"], "blockio")

    def test_stage_extension_rejects_a_failed_blockio_report_before_any_docker_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = blockio_report(); value["image"]["checks"][0]["status"] = "failed"
            publish.save(root / "report.json", value)
            args = SimpleNamespace(report=root / "report.json", extension="blockio", architecture="amd64",
                                   revision="a" * 40, run_id="123-1", output=root / "candidate.json")
            with mock.patch.object(publish, "run") as run, self.assertRaises(publish.PublishError):
                publish.stage_extension(args)
            run.assert_not_called()
            self.assertFalse(args.output.exists())

    def test_blockio_promotion_needs_both_platforms_and_only_blockio_candidates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # A failed architecture uploads no candidate, which blocks promotion.
            extension_candidates(root / "one", architectures=("arm64",), extension="blockio")
            with self.assertRaises(publish.PublishError):
                publish.collect_extension_candidates(root / "one", "a" * 40, "123-1", "blockio")
            extension_candidates(root / "two", extension="blockio")
            self.assertEqual(set(publish.collect_extension_candidates(root / "two", "a" * 40, "123-1", "blockio")),
                             {("blockio", "amd64"), ("blockio", "arm64")})
            for revision, run_id in (("b" * 40, "123-1"), ("a" * 40, "124-1")):
                with self.subTest(revision=revision, run_id=run_id), self.assertRaises(publish.PublishError):
                    publish.collect_extension_candidates(root / "two", revision, run_id, "blockio")
            extension_candidates(root / "mixed", extension="blockio")
            extension_candidates(root / "mixed", extension="netem")
            for extension in ("blockio", "netem"):
                with self.subTest(extension=extension), self.assertRaises(publish.PublishError):
                    publish.collect_extension_candidates(root / "mixed", "a" * 40, "123-1", extension)

    def test_blockio_promotion_tags_only_the_blockio_helper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); extension_candidates(root / "candidates", extension="blockio")
            observed, args = promote_with_fake_registry(self, root, "blockio")
            self.assertEqual(set(observed), {publish.REGISTRY + ":extension-blockio-v1",
                                             publish.REGISTRY + ":extension-blockio-v1-linux-amd64",
                                             publish.REGISTRY + ":extension-blockio-v1-linux-arm64"})
            images = {"blockio": {"amd64": digest(70), "arm64": digest(71)}}
            self.assertEqual(json.loads(args.output.read_text())["images"], images)
            self.assertEqual(publish.published_reference("blockio", "arm64", json.dumps(images)),
                             publish.REGISTRY + "@" + digest(71))

    def test_extension_health_reports_a_blockio_tag_without_both_platforms(self):
        def raw(reference):
            if "@" in reference:
                return {"config": {}}
            architectures = ("amd64",) if "extension-blockio-v1" in reference else publish.ARCHITECTURES
            return {"manifests": [{"platform": {"os": "linux", "architecture": a}, "digest": digest(2)}
                                  for a in architectures]}
        with mock.patch.object(publish, "raw_manifest", side_effect=raw), mock.patch("sys.stdout"), \
                mock.patch("sys.stderr") as stderr, self.assertRaises(publish.PublishError):
            publish.extension_health(SimpleNamespace())
        reported = "".join(str(call) for call in stderr.write.call_args_list)
        self.assertIn("extension-blockio-v1: tag does not list exactly", reported)
        self.assertNotIn("extension-netem-v1", reported)
        self.assertNotIn("extension-capture-v1", reported)

    def test_blockio_publication_is_its_own_workflow_route(self):
        root = Path(publish.__file__).resolve().parents[1] / ".github" / "workflows"
        workflow = (root / "test.yml").read_text()
        gate = ("inputs.publish && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
                " && github.actor == github.repository_owner && github.triggering_actor == github.repository_owner")
        job = workflow[workflow.index("  blockio-extension:"):workflow.index("  promote-extension:")]
        self.assertIn("--extension blockio --image ceph-check:extension-blockio", job)
        self.assertNotIn("--functional", job)
        # The read-only check job keeps its report and image; the stage job
        # loads and uploads exactly those.
        check = job[:job.index("\n  stage-blockio-extension:")]
        self.assertNotIn("packages: write", check)
        self.assertNotIn("publish.py stage-extension", check)
        self.assertIn('cp "$RUNNER_TEMP/blockio/extension-report.json" "$RUNNER_TEMP/blockio-tested/report/"', check)
        stage = workflow[workflow.index("  stage-blockio-extension:"):]
        stage = stage[:stage.index("\n\n  ")]
        self.assertIn("if: " + gate + "\n", stage)
        self.assertIn("needs: blockio-extension\n", stage)
        self.assertIn("name: extension-tested-blockio-${{ matrix.architecture }}", stage)
        self.assertIn('--report "$RUNNER_TEMP/tested/report/extension-report.json"', stage)
        promote = workflow[workflow.index("  promote-blockio-extension:"):workflow.index("  verify-published-blockio-extension:")]
        self.assertIn("if: " + gate + "\n", promote)
        # Only the blockio jobs gate the blockio promotion, and the reverse.
        self.assertIn("needs: stage-blockio-extension\n", promote)
        self.assertIn("pattern: extension-candidate-blockio-*\n", promote)
        self.assertIn("--extension blockio --candidates", promote)
        for other in ("promote-extension:", "promote-capture-extension:"):
            section = workflow[workflow.index("  " + other):]
            section = section[:section.index("\n  ", 3)]
            self.assertNotIn("blockio", section)
        verify = workflow[workflow.index("  verify-published-blockio-extension:"):]
        self.assertIn("extension: blockio\n", verify)
        self.assertIn("images: ${{ needs.promote-blockio-extension.outputs.images }}", verify)
        published = (root / "published-extension.yml").read_text()
        recheck = published[published.index("  published-blockio-extension:"):]
        self.assertIn("if: inputs.extension == 'blockio'", recheck)
        self.assertIn("image/publish.py published-reference", recheck)
        self.assertIn("--extension blockio --image \"$reference\"", recheck)
        self.assertIn("options: [netem, capture, blockio, clock, insmoder]", published)


class ClockPublicationTests(unittest.TestCase):

    def test_the_clock_gate_is_a_quick_report_with_a_load_in_every_release_target(self):
        good = clock_report()
        publish.validate_extension_report(good, "clock", "amd64")
        targets = publish.extension_targets("clock")
        self.assertEqual(targets, publish.extension_targets("netem"))
        self.assertEqual(len(targets), 2 * len(publish.releases.published()))
        first = sorted(targets)[0]
        bad = {}
        def case(name, change):
            value = copy.deepcopy(good); change(value); bad[name] = value
        case("functional level", lambda v: v.update(level="functional"))
        case("a missing target", lambda v: v["targets"].pop(first))
        case("a failed load", lambda v: v["targets"][first].update(status="failed"))
        case("a load problem", lambda v: v["targets"][first].update(problems=["+3600: not mapped"]))
        case("no problems recorded", lambda v: v["targets"][first].pop("problems"))
        case("no samples", lambda v: v["targets"][first].update(samples=[]))
        case("another interposer", lambda v: v["targets"][first].update(interposer_sha256="e" * 64))
        case("another helper", lambda v: v["targets"][first].update(helper_image_id=digest(51)))
        case("another platform", lambda v: v["targets"][first].update(platform="linux/arm64"))
        case("leftovers", lambda v: v["targets"][first]["cleanup"].update(leftovers=["x"]))
        case("no recorded hash", lambda v: v["image"]["versions"].pop("interposer_sha256"))
        case("a short hash", lambda v: v["image"]["versions"].update(interposer_sha256="f" * 12))
        for dropped in ("symbol:syscall", "glibc-bound", "hash", "manifest:default-build", "interposer:single"):
            case("without " + dropped, lambda v, d=dropped: v["image"].update(
                checks=[entry for entry in v["image"]["checks"] if entry["name"] != d]))
            case("failed " + dropped, lambda v, d=dropped: [entry.update(status="failed")
                                                           for entry in v["image"]["checks"] if entry["name"] == d])
        for name, value in bad.items():
            with self.subTest(name), self.assertRaises(publish.PublishError):
                publish.validate_extension_report(value, "clock", "amd64")
        with self.assertRaises(publish.PublishError):
            publish.validate_extension_report(good, "clock", "arm64")
        publish.validate_extension_report(clock_report("arm64"), "clock", "arm64")

    def test_stage_extension_uploads_the_quick_checked_clock_helper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); publish.save(root / "clock" / "extension-report.json", clock_report())
            local = {"Id": digest(50), "Os": "linux", "Architecture": "amd64", "RootFS": {"Layers": [digest(100)]},
                     "Config": {"Labels": {"io.ceph-testcontainers.extension": "clock"}}}
            calls = []
            def run(command):
                calls.append(command)
                return json.dumps([local]) if command[:3] == ["docker", "image", "inspect"] else ""
            args = SimpleNamespace(report=root / "clock" / "extension-report.json", extension="clock",
                                   architecture="amd64", revision="a" * 40, run_id="123-1",
                                   output=root / "candidate" / "extension-candidate.json")
            with mock.patch.object(publish, "run", side_effect=run), \
                    mock.patch.object(publish, "manifest", return_value={"digest": digest(70)}), \
                    mock.patch.object(publish, "verify_image"), mock.patch("sys.stdout"):
                publish.stage_extension(args)
            self.assertIn(["docker", "tag", digest(50), publish.REGISTRY + ":ci-123-1-extension-clock-v1-linux-amd64"],
                          calls)
            saved = json.loads(args.output.read_text())
            self.assertEqual((saved["status"], saved["gate"], saved["targets"], saved["versions"]["interposer_sha256"]),
                             ("passed", "quick", sorted(publish.extension_targets("clock")), "f" * 64))

    def test_clock_promotion_tags_only_the_clock_helper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            extension_candidates(root / "one", architectures=("amd64",), extension="clock")
            with self.assertRaises(publish.PublishError):
                publish.collect_extension_candidates(root / "one", "a" * 40, "123-1", "clock")
            extension_candidates(root / "mixed", extension="clock")
            extension_candidates(root / "mixed", extension="blockio")
            with self.assertRaises(publish.PublishError):
                publish.collect_extension_candidates(root / "mixed", "a" * 40, "123-1", "clock")
            extension_candidates(root / "candidates", extension="clock")
            observed, args = promote_with_fake_registry(self, root, "clock")
            self.assertEqual(set(observed), {publish.REGISTRY + ":extension-clock-v1",
                                             publish.REGISTRY + ":extension-clock-v1-linux-amd64",
                                             publish.REGISTRY + ":extension-clock-v1-linux-arm64"})
            images = {"clock": {"amd64": digest(70), "arm64": digest(71)}}
            self.assertEqual(json.loads(args.output.read_text())["images"], images)
            self.assertEqual(publish.published_reference("clock", "amd64", json.dumps(images)),
                             publish.REGISTRY + "@" + digest(70))

    def test_clock_publication_is_its_own_workflow_route(self):
        root = Path(publish.__file__).resolve().parents[1] / ".github" / "workflows"
        workflow = (root / "test.yml").read_text()
        gate = ("inputs.publish && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
                " && github.actor == github.repository_owner && github.triggering_actor == github.repository_owner")
        job = workflow[workflow.index("  clock-extension:"):workflow.index("  promote-extension:")]
        self.assertIn("--extension clock --image ceph-check:extension-clock", job)
        self.assertNotIn("--functional", job)
        # The same release targets as the publication gate.
        self.assertIn('python3 image/releases.py official "$release"', job)
        self.assertIn('python3 image/releases.py role "$release" official essential', job)
        # The read-only check job keeps its report and image; the stage job
        # loads and uploads exactly those.
        check = job[:job.index("\n  stage-clock-extension:")]
        self.assertNotIn("packages: write", check)
        self.assertNotIn("publish.py stage-extension", check)
        self.assertIn('cp "$RUNNER_TEMP/clock/extension-report.json" "$RUNNER_TEMP/clock-tested/report/"', check)
        stage = workflow[workflow.index("  stage-clock-extension:"):]
        stage = stage[:stage.index("\n\n  ")]
        self.assertIn("if: " + gate + "\n", stage)
        self.assertIn("needs: clock-extension\n", stage)
        self.assertIn("name: extension-tested-clock-${{ matrix.architecture }}", stage)
        self.assertIn('--report "$RUNNER_TEMP/tested/report/extension-report.json"', stage)
        promote = workflow[workflow.index("  promote-clock-extension:"):workflow.index("  verify-published-clock-extension:")]
        self.assertIn("if: " + gate + "\n", promote)
        self.assertIn("needs: stage-clock-extension\n", promote)
        self.assertIn("pattern: extension-candidate-clock-*\n", promote)
        self.assertIn("--extension clock --candidates", promote)
        for other in ("promote-extension:", "promote-capture-extension:", "promote-blockio-extension:",
                      "blockio-extension:", "capture-extension:", "netem-extension:"):
            section = workflow[workflow.index("\n  " + other) + 1:]
            section = section[:section.index("\n  ", 3)]
            self.assertNotIn("clock", section)
        verify = workflow[workflow.index("  verify-published-clock-extension:"):]
        self.assertIn("extension: clock\n", verify)
        self.assertIn("images: ${{ needs.promote-clock-extension.outputs.images }}", verify)
        published = (root / "published-extension.yml").read_text()
        recheck = published[published.index("  published-clock-extension:"):]
        self.assertIn("if: inputs.extension == 'clock'", recheck)
        self.assertIn("image/publish.py published-reference", recheck)
        self.assertIn("--extension clock --image \"$reference\"", recheck)
        self.assertIn('python3 image/releases.py role "$release" official essential', recheck)
        self.assertNotIn("--functional", recheck)


class ExtensionPublicationTests(unittest.TestCase):

    def test_extension_reports_need_functional_contract_labels_and_every_release_target(self):
        good = extension_report()
        publish.validate_extension_report(good, "netem", "arm64")
        bad = []
        value = copy.deepcopy(good); value["level"] = "quick"; bad.append(value)
        value = copy.deepcopy(good); value["contract"] = "2"; bad.append(value)
        value = copy.deepcopy(good); value["checker_sha256"] = "0" * 64; bad.append(value)
        value = copy.deepcopy(good); value["image"]["labels"] = {}; bad.append(value)
        value = copy.deepcopy(good); value["kernel"]["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); value["kernel"]["cleanup"]["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good); del value["targets"][publish.releases.official("19.2.5")]; bad.append(value)
        value = copy.deepcopy(good); del value["targets"][publish.releases.published_role("20.2.4", "official", "essential")]; bad.append(value)
        value = copy.deepcopy(good)
        next(iter(value["targets"].values()))["cleanup"]["leftovers"] = ["ceph-extension-check-x"]; bad.append(value)
        # Every selector profile of the contract, in every release target.
        value = copy.deepcopy(good); del value["selectors"]; bad.append(value)
        value = copy.deepcopy(good); del value["selectors"]["multi-peer-u32"]; bad.append(value)
        value = copy.deepcopy(good); del value["selectors"]["ipv6-tcp-u32"][publish.releases.published_role("19.2.5", "official", "essential")]
        bad.append(value)
        value = copy.deepcopy(good)
        next(iter(value["selectors"]["ipv4-tcp-u32"].values()))["status"] = "failed"; bad.append(value)
        value = copy.deepcopy(good)
        next(iter(value["selectors"]["multi-peer-u32"].values()))["cleanup"]["leftovers"] = ["x"]; bad.append(value)
        # The bandwidth and packet-fault profiles, functionally, in every release target.
        for key in ("rate", "packet_faults"):
            value = copy.deepcopy(good); del value[key]; bad.append(value)
            value = copy.deepcopy(good); value[key]["scope"] = "parser"; bad.append(value)
            value = copy.deepcopy(good); value[key]["status"] = "failed"; bad.append(value)
            value = copy.deepcopy(good); del value[key]["targets"][publish.releases.published_role("20.2.4", "official", "essential")]
            bad.append(value)
            value = copy.deepcopy(good)
            next(iter(value[key]["targets"].values()))["cleanup"]["leftovers"] = ["x"]; bad.append(value)
        for value in bad:
            with self.assertRaises(publish.PublishError):
                publish.validate_extension_report(value, "netem", "arm64")
        with self.assertRaises(publish.PublishError):
            publish.validate_extension_report(good, "netem", "amd64")

    def test_stage_extension_rejects_failed_report_before_any_docker_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = extension_report(); value["status"] = "failed"
            publish.save(root / "report.json", value)
            args = SimpleNamespace(report=root / "report.json", extension="netem", architecture="arm64")
            with mock.patch.object(publish, "run") as run, self.assertRaises(publish.PublishError):
                publish.stage_extension(args)
            run.assert_not_called()

    def test_stage_extension_uploads_the_tested_helper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); publish.save(root / "report.json", extension_report())
            local = {"Id": digest(50), "Os": "linux", "Architecture": "arm64", "RootFS": {"Layers": [digest(100)]},
                     "Config": {"Labels": {"io.ceph-testcontainers.extension": "netem"}}}
            calls = []
            def run(command):
                calls.append(command)
                return json.dumps([local]) if command[:3] == ["docker", "image", "inspect"] else ""
            args = SimpleNamespace(report=root / "report.json", extension="netem", architecture="arm64",
                                   revision="a" * 40, run_id="123-1", output=root / "extension-candidate.json")
            with mock.patch.object(publish, "run", side_effect=run), \
                    mock.patch.object(publish, "manifest", return_value={"digest": digest(70)}), \
                    mock.patch.object(publish, "verify_image") as verify:
                publish.stage_extension(args)
            self.assertIn(["docker", "tag", digest(50), publish.REGISTRY + ":ci-123-1-extension-netem-v1-linux-arm64"], calls)
            saved = json.loads(args.output.read_text())
            self.assertEqual((saved["status"], saved["image"]["digest"]), ("passed", digest(70)))
            self.assertEqual(verify.call_args.args[0]["extension"], "netem")

    def test_uploaded_helper_must_carry_its_extension_label(self):
        entry = {"digest": digest(70), "config_digest": digest(60), "architecture": "arm64",
                 "extension": "netem", "rootfs_diff_ids": [digest(100)]}
        image = {"os": "linux", "architecture": "arm64", "rootfs": {"diff_ids": [digest(100)]},
                 "config": {"Labels": {"io.ceph-testcontainers.extension": "netem"}}}
        with mock.patch.object(publish, "raw_manifest", return_value={"config": {"digest": digest(60)}}), \
                mock.patch.object(publish, "run", return_value=json.dumps(image)):
            publish.verify_image(entry)
        image["config"]["Labels"] = {"io.ceph-testcontainers.role": "essential"}
        with mock.patch.object(publish, "raw_manifest", return_value={"config": {"digest": digest(60)}}), \
                mock.patch.object(publish, "run", return_value=json.dumps(image)), self.assertRaises(publish.PublishError):
            publish.verify_image(entry)

    def test_extension_retry_keeps_validated_platforms_from_earlier_attempts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            extension_candidates(root)
            path = root / "netem-arm64/extension-candidate.json"
            value = json.loads(path.read_text())
            value["run_id"] = "123-3"
            publish.save(path, value)
            found = publish.collect_extension_candidates(root, "a" * 40, "123-3", "netem")
            self.assertEqual({v["run_id"] for v in found.values()}, {"123-1", "123-3"})
            for identity in ("124-1", "123-4", "123-0", "123-01", "123", None, 123):
                with self.subTest(identity=identity):
                    value["run_id"] = identity
                    publish.save(path, value)
                    with self.assertRaises(publish.PublishError):
                        publish.collect_extension_candidates(root, "a" * 40, "123-3", "netem")

            value["run_id"] = "123-3"
            publish.save(path, value)
            publish.save(root / "duplicate/extension-candidate.json", value)
            with self.assertRaisesRegex(publish.PublishError, "Duplicate extension candidate"):
                publish.collect_extension_candidates(root, "a" * 40, "123-3", "netem")

    def test_extension_promotion_needs_both_platforms_from_one_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            extension_candidates(root / "one", architectures=("arm64",))
            extension_candidates(root / "two")
            with self.assertRaises(publish.PublishError):
                publish.collect_extension_candidates(root / "one", "a" * 40, "123-1", "netem")
            self.assertEqual(len(publish.collect_extension_candidates(root / "two", "a" * 40, "123-1", "netem")), 2)
            with self.assertRaises(publish.PublishError):
                publish.collect_extension_candidates(root / "two", "a" * 40, "124-1", "netem")

    def test_extension_promotion_uses_only_verified_digests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); extension_candidates(root / "candidates")
            retried = root / "candidates/netem-arm64/extension-candidate.json"
            candidate = json.loads(retried.read_text()); candidate["run_id"] = "123-3"
            publish.save(retried, candidate)
            observed = {}
            def run(command):
                observed[command[command.index("--tag") + 1]] = command[command.index("--tag") + 2:]
                return ""
            def manifest(tag):
                references = observed.get(tag)
                return {"digest": references[0].split("@", 1)[1] if references and len(references) == 1 else digest(999)}
            def raw(tag):
                return {"manifests": [{"platform": {"os": "linux", "architecture": architecture},
                                       "digest": reference.split("@", 1)[1]}
                                      for architecture, reference in zip(publish.ARCHITECTURES, observed[tag])]}
            args = SimpleNamespace(extension="netem", candidates=root / "candidates", revision="a" * 40, run_id="123-3",
                                   output=root / "promotion.json", github_output=root / "outputs")
            with mock.patch.object(publish, "run", side_effect=run), mock.patch.object(publish, "manifest", side_effect=manifest), \
                    mock.patch.object(publish, "raw_manifest", side_effect=raw), \
                    mock.patch.object(publish, "previous_manifest", return_value=None), \
                    mock.patch.object(publish, "verify_image") as verify:
                publish.promote_extension(args)
            saved = json.loads(args.output.read_text())
            self.assertEqual(saved["run_id"], "123-3")
            self.assertEqual(saved["candidate_runs"], {"amd64": "123-1", "arm64": "123-3"})
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(set(observed), {publish.extension_tag("netem"), publish.extension_tag("netem", "amd64"),
                                             publish.extension_tag("netem", "arm64")})
            self.assertEqual(observed[publish.extension_tag("netem")],
                             [publish.REGISTRY + "@" + digest(70), publish.REGISTRY + "@" + digest(71)])
            self.assertEqual(json.loads(args.output.read_text())["images"], {"netem": {"amd64": digest(70), "arm64": digest(71)}})
            self.assertEqual(publish.extension_tag("netem"), publish.REGISTRY + ":extension-netem-v1")

    def test_a_failed_extension_promotion_step_keeps_the_verified_steps_and_never_passes(self):
        # As for the role images: a wrong platform digest after the write, or
        # an index with a swapped or an extra child, stops the promotion with
        # every earlier verified step checkpointed and no passed receipt.
        for wrong in ("digest", "swapped", "extra"):
            with self.subTest(wrong=wrong), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); extension_candidates(root / "candidates")
                observed = {}
                def run(command):
                    observed[command[command.index("--tag") + 1]] = command[command.index("--tag") + 2:]
                    return ""
                def manifest(tag):
                    references = observed.get(tag)
                    if tag == publish.extension_tag("netem", "arm64") and wrong == "digest":
                        return {"digest": digest(999)}
                    return {"digest": references[0].split("@", 1)[1] if references and len(references) == 1
                            else digest(999)}
                def raw(tag):
                    children = [{"platform": {"os": "linux", "architecture": architecture},
                                 "digest": reference.split("@", 1)[1]}
                                for architecture, reference in zip(publish.ARCHITECTURES, observed[tag])]
                    if wrong == "swapped":
                        children[0]["digest"], children[1]["digest"] = children[1]["digest"], children[0]["digest"]
                    if wrong == "extra":
                        children.append({"platform": {"os": "linux", "architecture": "amd64"}, "digest": digest(998)})
                    return {"manifests": children}
                args = SimpleNamespace(extension="netem", candidates=root / "candidates", revision="a" * 40,
                                       run_id="123-1", output=root / "promotion.json", github_output=root / "outputs")
                with mock.patch.object(publish, "run", side_effect=run), \
                        mock.patch.object(publish, "manifest", side_effect=manifest), \
                        mock.patch.object(publish, "raw_manifest", side_effect=raw), \
                        mock.patch.object(publish, "previous_manifest", return_value=None), \
                        mock.patch.object(publish, "verify_image"), mock.patch("sys.stdout"), \
                        self.assertRaises(publish.PublishError):
                    publish.promote_extension(args)
                saved = json.loads(args.output.read_text())
                self.assertEqual(saved["status"], "promoting")
                self.assertNotIn("finished_at", saved)
                self.assertFalse(args.github_output.exists())
                self.assertEqual(saved["indexes"], {})
                # The amd64 platform tag was written and verified first.
                platforms = {publish.extension_tag("netem", "amd64")} if wrong == "digest" else \
                    {publish.extension_tag("netem", "amd64"), publish.extension_tag("netem", "arm64")}
                self.assertEqual(set(saved["platforms"]), platforms)

    def test_extension_health_reports_a_helper_tag_without_both_platforms(self):
        def raw(reference):
            if "@" in reference:
                return {"config": {}}
            return {"manifests": [{"platform": {"os": "linux", "architecture": "arm64"}, "digest": digest(2)}]}
        with mock.patch.object(publish, "raw_manifest", side_effect=raw), mock.patch("sys.stdout"), \
                mock.patch("sys.stderr") as stderr, self.assertRaises(publish.PublishError):
            publish.extension_health(SimpleNamespace())
        reported = "".join(str(call) for call in stderr.write.call_args_list)
        for extension in ("netem", "capture", "blockio", "clock", "insmoder"):
            self.assertIn("extension-" + extension + "-v1", reported)

    def test_extension_promotion_takes_one_extension_and_rejects_another_ones_candidates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            extension_candidates(root / "capture", extension="capture")
            self.assertEqual(set(publish.collect_extension_candidates(root / "capture", "a" * 40, "123-1", "capture")),
                             {("capture", "amd64"), ("capture", "arm64")})
            with self.assertRaises(publish.PublishError):
                publish.collect_extension_candidates(root / "capture", "a" * 40, "123-1", "netem")
            # A platform whose own check failed uploads nothing, which blocks promotion.
            extension_candidates(root / "one", architectures=("amd64",), extension="capture")
            with self.assertRaises(publish.PublishError):
                publish.collect_extension_candidates(root / "one", "a" * 40, "123-1", "capture")
            extension_candidates(root / "mixed", extension="capture")
            extension_candidates(root / "mixed", extension="netem")
            for extension in ("netem", "capture"):
                with self.subTest(extension=extension), self.assertRaises(publish.PublishError):
                    publish.collect_extension_candidates(root / "mixed", "a" * 40, "123-1", extension)

    def test_capture_promotion_tags_only_the_capture_helper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); extension_candidates(root / "candidates", extension="capture")
            observed = {}
            def run(command):
                observed[command[command.index("--tag") + 1]] = command[command.index("--tag") + 2:]
                return ""
            def manifest(tag):
                references = observed.get(tag)
                return {"digest": references[0].split("@", 1)[1] if references and len(references) == 1 else digest(999)}
            def raw(tag):
                return {"manifests": [{"platform": {"os": "linux", "architecture": architecture},
                                       "digest": reference.split("@", 1)[1]}
                                      for architecture, reference in zip(publish.ARCHITECTURES, observed[tag])]}
            args = SimpleNamespace(extension="capture", candidates=root / "candidates", revision="a" * 40,
                                   run_id="123-1", output=root / "promotion.json", github_output=root / "outputs")
            with mock.patch.object(publish, "run", side_effect=run), mock.patch.object(publish, "manifest", side_effect=manifest), \
                    mock.patch.object(publish, "raw_manifest", side_effect=raw), \
                    mock.patch.object(publish, "previous_manifest", return_value=None), \
                    mock.patch.object(publish, "verify_image") as verify, mock.patch("sys.stdout"):
                publish.promote_extension(args)
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(set(observed), {publish.REGISTRY + ":extension-capture-v1",
                                             publish.REGISTRY + ":extension-capture-v1-linux-amd64",
                                             publish.REGISTRY + ":extension-capture-v1-linux-arm64"})
            images = {"capture": {"amd64": digest(70), "arm64": digest(71)}}
            self.assertEqual(json.loads(args.output.read_text())["images"], images)
            self.assertEqual((root / "outputs").read_text(), "images=" + json.dumps(images, separators=(",", ":")) + "\n")
        args.extension = "tc"
        with self.assertRaises(publish.PublishError):
            publish.promote_extension(args)

    def capture_report(self, architecture="amd64"):
        report = {"status": "passed", "image": {"image_id": digest(50), "platform": "linux/" + architecture,
                                                 "versions": {"tcpdump": "tcpdump version 4.99.3"}},
                  "contract": "1", "targets": {"quay.io/ceph/ceph:v20.2.4": {}}, "environment": {}}
        return report

    def stage_capture(self, root, extra=None, calls=None):
        report_directory = root / "capture"
        publish.save(report_directory / "extension-report.json", self.capture_report())
        for name, content in (extra or {}).items():
            (report_directory / name).parent.mkdir(parents=True, exist_ok=True)
            (report_directory / name).write_bytes(content)
        local = {"Id": digest(50), "Os": "linux", "Architecture": "amd64", "RootFS": {"Layers": [digest(100)]},
                 "Config": {"Labels": {"io.ceph-testcontainers.extension": "capture"}}}
        calls = [] if calls is None else calls
        def run(command):
            calls.append(command)
            return json.dumps([local]) if command[:3] == ["docker", "image", "inspect"] else ""
        args = SimpleNamespace(report=report_directory / "extension-report.json", extension="capture",
                               architecture="amd64", revision="a" * 40, run_id="123-1",
                               output=root / "candidate" / "extension-candidate.json")
        # The report's content is validated separately; this checks the staging.
        with mock.patch.object(publish, "validate_extension_report"), \
                mock.patch.object(publish, "run", side_effect=run), \
                mock.patch.object(publish, "manifest", return_value={"digest": digest(70)}), \
                mock.patch.object(publish, "verify_image"), mock.patch("sys.stdout"):
            publish.stage_extension(args)
        return calls, args

    def test_stage_extension_uploads_the_tested_capture_helper(self):
        with tempfile.TemporaryDirectory() as temporary:
            calls, args = self.stage_capture(Path(temporary), {"capture-1/result.json": b"{}", "quick.log": b"ok"})
            self.assertIn(["docker", "tag", digest(50), publish.REGISTRY + ":ci-123-1-extension-capture-v1-linux-amd64"],
                          calls)
            saved = json.loads(args.output.read_text())
            self.assertEqual((saved["status"], saved["extension"], saved["image"]["digest"]),
                             ("passed", "capture", digest(70)))
            self.assertEqual(saved["versions"], {"tcpdump": "tcpdump version 4.99.3"})
            self.assertFalse({"selectors", "kernel"} & set(saved))

    def test_stage_extension_refuses_a_capture_report_directory_with_raw_captures(self):
        for name, content in (("capture-1/traffic.pcap", b"anything"),
                              ("capture-1/result.json", b"\xd4\xc3\xb2\xa1" + b"\x00" * 20),
                              ("x.bin", b"\x0a\x0d\x0d\x0a")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                calls = []
                with self.assertRaisesRegex(publish.PublishError, "raw captures"):
                    self.stage_capture(Path(temporary), {name: content}, calls)
                self.assertEqual(calls, [])

    def test_raw_captures_are_found_by_name_or_magic(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(publish.raw_captures(root / "missing"), [])
            (root / "report").mkdir()
            (root / "report" / "extension-report.json").write_text("{}")
            (root / "report" / "quick.log").write_text("CHECK\tpassed\tcapture:loopback\n")
            self.assertEqual(publish.raw_captures(root / "report"), [])
            (root / "report" / "run").mkdir()
            (root / "report" / "run" / "bound.pcap").write_bytes(b"")
            (root / "report" / "run" / "data").write_bytes(b"\xa1\xb2\xc3\xd4rest")
            self.assertEqual(publish.raw_captures(root / "report"), ["run/bound.pcap", "run/data"])
            with mock.patch("sys.stderr"), self.assertRaises(publish.PublishError):
                publish.check_artifacts(SimpleNamespace(directory=root / "report"))

    def test_published_reference_needs_the_extensions_digests_for_both_platforms(self):
        images = {"netem": {"amd64": digest(1), "arm64": digest(2)}, "capture": {"amd64": digest(3), "arm64": digest(4)}}
        self.assertEqual(publish.published_reference("capture", "arm64", json.dumps(images)),
                         publish.REGISTRY + "@" + digest(4))
        self.assertEqual(publish.published_reference("netem", "amd64", json.dumps({"netem": images["netem"]})),
                         publish.REGISTRY + "@" + digest(1))
        bad = [("capture", {"netem": images["netem"]}),
               ("capture", {"capture": {"amd64": digest(3)}}),
               ("capture", {"capture": {"amd64": digest(3), "arm64": "latest"}}),
               ("capture", dict(images, tc={"amd64": digest(5), "arm64": digest(6)})),
               ("tc", {"tc": {"amd64": digest(5), "arm64": digest(6)}}),
               ("capture", [])]
        for extension, value in bad:
            with self.subTest(extension=extension, value=value), self.assertRaises(publish.PublishError):
                publish.published_reference(extension, "amd64", json.dumps(value))

    def test_a_change_to_the_shared_image_admission_changes_the_checker_fingerprint(self):
        # The extension checker admits the helper and every target through
        # check.inspect_image. A report from before a change to it must not
        # pass for the changed checker; the same sources still accept it.
        script = """import json, sys
sys.path.insert(0, sys.argv[1])
import check
import publish
try:
    check.inspect_image("helper", None)
    admitted = True
except check.CheckError:
    admitted = False
try:
    publish.validate_extension_report(json.load(open(sys.argv[2])), "blockio", "amd64")
    accepted = True
except publish.PublishError:
    accepted = False
print(json.dumps({"admitted": admitted, "accepted": accepted,
                  "fingerprint": publish.extensions().checker_sha256()}))
"""
        source = Path(publish.__file__).resolve().parent
        report = blockio_report()
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                copy_root = root / "image"
                shutil.copytree(source, copy_root, ignore=shutil.ignore_patterns("__pycache__"))
                if changed:
                    checker = copy_root / "check.py"
                    text = checker.read_text()
                    signature = "def inspect_image(reference, platform):\n"
                    self.assertIn(signature, text)
                    checker.write_text(text.replace(signature, signature + "    raise CheckError("
                                                    "'audit: changed image admission refuses all images')\n", 1))
                (root / "report.json").write_text(json.dumps(report))
                result = subprocess.run([sys.executable, "-c", script, str(copy_root), str(root / "report.json")],
                                        capture_output=True, text=True, check=True)
                observed = json.loads(result.stdout)
                if changed:
                    self.assertFalse(observed["admitted"])
                self.assertEqual(observed["fingerprint"] == report["checker_sha256"], not changed)
                self.assertEqual(observed["accepted"], not changed)

    def test_release_health_does_not_import_the_extension_checker(self):
        script = """import sys
sys.path.insert(0, sys.argv[1])
from types import SimpleNamespace
import publish
indexes = {publish.releases.published_role(r,v,k) for r in publish.releases.published() for v in publish.VARIANTS for k in publish.releases.published_roles(r,v)}
publish.raw_manifest = lambda reference: {"config": {}} if reference not in indexes else {"manifests": [
    {"platform": {"os": "linux", "architecture": a}, "digest": "sha256:" + "1" * 64} for a in ("amd64", "arm64")]}
publish.health(SimpleNamespace(releases=publish.releases.published()))
print("extension_check" in sys.modules)
"""
        loaded = subprocess.run([sys.executable, "-c", script, str(Path(publish.__file__).parent)],
                                capture_output=True, text=True, check=True)
        self.assertEqual(loaded.stdout.strip().splitlines()[-1], "False")

    def test_release_publication_does_not_import_the_extension_checker(self):
        loaded = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import publish; "
                                 "print('extension_check' in sys.modules)", str(Path(publish.__file__).parent)],
                                capture_output=True, text=True, check=True)
        self.assertEqual(loaded.stdout.strip(), "False")


def insmoder_report(architecture="arm64"):
    value = copy.deepcopy(blockio_report(architecture))
    value["extension"] = "insmoder"
    value["image"].update(checks=quick_checks("insmoder"), versions={"kmod": "kmod version 30"})
    value["image"]["labels"]["io.ceph-testcontainers.extension"] = "insmoder"
    return value


class InsmoderPublicationTests(unittest.TestCase):

    def test_a_passing_quick_report_with_the_kmod_version_is_the_insmoder_gate(self):
        good = insmoder_report()
        publish.validate_extension_report(good, "insmoder", "arm64")
        self.assertEqual(publish.extension_targets("insmoder"), set())
        bad = []
        value = copy.deepcopy(good); value["level"] = "functional"; bad.append(value)
        value = copy.deepcopy(good); value["image"]["versions"] = {}; bad.append(value)
        value = copy.deepcopy(good)
        value["image"]["checks"] = [c for c in value["image"]["checks"] if c["name"] != "payload:none"]; bad.append(value)
        value = copy.deepcopy(good)
        value["targets"] = {"quay.io/ceph/ceph:v20.2.4": {"status": "passed", "cleanup": {"status": "passed"}}}
        bad.append(value)
        for value in bad:
            with self.subTest(value=value), self.assertRaises(publish.PublishError):
                publish.validate_extension_report(value, "insmoder", "arm64")
        self.assertEqual(publish.extension_tag("insmoder", "arm64"),
                         publish.REGISTRY + ":extension-insmoder-v1-linux-arm64")

    def test_insmoder_publication_is_its_own_workflow_route(self):
        root = Path(publish.__file__).resolve().parents[1] / ".github" / "workflows"
        workflow = (root / "test.yml").read_text()
        gate = ("inputs.publish && github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"
                " && github.actor == github.repository_owner && github.triggering_actor == github.repository_owner")
        job = workflow[workflow.index("  insmoder-extension:"):workflow.index("  promote-insmoder-extension:")]
        self.assertIn("make insmoder-image", job)
        self.assertIn("--extension insmoder --image ceph-check:extension-insmoder", job)
        self.assertNotIn("--functional", job)
        self.assertNotIn("--privileged", job)
        # The read-only check job keeps its report and image; the stage job
        # loads and uploads exactly those.
        check = job[:job.index("\n  stage-insmoder-extension:")]
        self.assertNotIn("packages: write", check)
        self.assertNotIn("publish.py stage-extension", check)
        self.assertIn('cp "$RUNNER_TEMP/insmoder/extension-report.json" "$RUNNER_TEMP/insmoder-tested/report/"', check)
        stage = workflow[workflow.index("  stage-insmoder-extension:"):]
        stage = stage[:stage.index("\n\n  ")]
        self.assertIn("if: " + gate + "\n", stage)
        self.assertIn("needs: insmoder-extension\n", stage)
        self.assertIn("name: extension-tested-insmoder-${{ matrix.architecture }}", stage)
        self.assertIn('--report "$RUNNER_TEMP/tested/report/extension-report.json"', stage)
        promote = workflow[workflow.index("  promote-insmoder-extension:"):
                           workflow.index("  verify-published-insmoder-extension:")]
        self.assertIn("if: " + gate + "\n", promote)
        self.assertIn("needs: stage-insmoder-extension\n", promote)
        self.assertIn("pattern: extension-candidate-insmoder-*\n", promote)
        self.assertIn("--extension insmoder --candidates", promote)
        for other in ("promote-extension:", "promote-capture-extension:", "promote-blockio-extension:",
                      "promote-clock-extension:", "blockio-extension:", "clock-extension:"):
            section = workflow[workflow.index("\n  " + other) + 1:]
            section = section[:section.index("\n  ", 3)]
            self.assertNotIn("insmoder", section)
        verify = workflow[workflow.index("  verify-published-insmoder-extension:"):]
        self.assertIn("extension: insmoder\n", verify)
        self.assertIn("images: ${{ needs.promote-insmoder-extension.outputs.images }}", verify)
        published = (root / "published-extension.yml").read_text()
        recheck = published[published.index("  published-insmoder-extension:"):]
        self.assertIn("if: inputs.extension == 'insmoder'", recheck)
        self.assertIn("--extension insmoder --image \"$reference\"", recheck)


if __name__ == "__main__":
    unittest.main()
