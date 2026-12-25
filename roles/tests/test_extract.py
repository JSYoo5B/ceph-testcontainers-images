import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build


class SourceInputTests(unittest.TestCase):
    def parse(self, arguments):
        with contextlib.redirect_stderr(io.StringIO()):
            return build.arguments(arguments)

    def test_source_image_is_the_only_input(self):
        with self.assertRaises(SystemExit):
            self.parse([])
        for removed in (["--deb-packages", "ceph.deb"], ["--base-image", "ubuntu:24.04"]):
            with self.subTest(arguments=removed), self.assertRaises(SystemExit):
                self.parse(["--source-image", "source"] + removed)
        self.assertEqual(self.parse(["--source-image", "quay.io/ceph/ceph:v20.2.4"]).source_image,
                         "quay.io/ceph/ceph:v20.2.4")

    def test_plan_archive_cannot_escape_build_context(self):
        for value in ("/groups/common.tar", "groups/../outside.tar", "manifests/common.tar", "groups/common.zip"):
            with self.subTest(value=value), self.assertRaises(build.BuildError):
                build.archive_path(value, "groups")

    def test_docker28_inspection_enforces_requested_platform(self):
        original = {"Id": "sha256:fixed", "Os": "linux", "Architecture": "arm64"}
        for requested, succeeds in (("linux/arm64", True), ("linux/amd64", False)):
            with self.subTest(platform=requested), mock.patch.object(build, "run", side_effect=[
                    json.dumps([original]), build.BuildError("unknown flag: --platform")]):
                if succeeds:
                    self.assertEqual(build.inspect_image("mutable:tag", requested), original)
                else:
                    with self.assertRaisesRegex(build.BuildError, "platform differs"):
                        build.inspect_image("mutable:tag", requested)

    def test_platform_selection_is_by_fixed_id_and_other_failures_are_preserved(self):
        original = {"Id": "sha256:fixed", "Os": "linux", "Architecture": "arm64"}
        with mock.patch.object(build, "run", side_effect=[json.dumps([original]),
                build.BuildError("missing manifest")]) as run, self.assertRaisesRegex(build.BuildError, "missing"):
            build.inspect_image("mutable:tag", "linux/arm64")
        self.assertEqual(run.call_args_list[1].args[0][-1], "sha256:fixed")


def common_only_plan():
    return {
        "source_image": "source@sha256:pinned", "oci_architecture": "arm64",
        "ceph_version": "ceph version 20.2.4 test",
        "ordered_groups": ["common"],
        "groups": {"common": {"archive": "groups/common.tar", "members": list(build.ROLES)}},
        "roles": {role: {"groups": ["common"], "manifest_archive": "manifests/" + role + ".tar",
                         "logical_regular_file_bytes": 1} for role in build.ROLES},
    }


class RuntimeEnvironmentTests(unittest.TestCase):
    def parse(self, values):
        with contextlib.redirect_stderr(io.StringIO()):
            return build.arguments(["--source-image", "source"] + values)

    def test_optional_repeatable_cli_preserves_values_and_empty_assignment(self):
        self.assertEqual(self.parse([]).runtime_env, {})
        args = self.parse(["--runtime-env", "TCMALLOC_STACKTRACE_METHOD=generic_fp",
                           "--runtime-env", 'LITERAL=$HOME/${UNSET:-x}/$(command); "quoted" \\path=a',
                           "--runtime-env", "EMPTY="])
        self.assertEqual(args.runtime_env, {
            "TCMALLOC_STACKTRACE_METHOD": "generic_fp",
            "LITERAL": '$HOME/${UNSET:-x}/$(command); "quoted" \\path=a', "EMPTY": ""})

    def test_invalid_names_duplicates_and_control_characters_rejected_before_build(self):
        invalid = [["NAME"], ["=empty"], ["1NAME=x"], ["A-B=x"], ["A B=x"],
                   ["A=x", "A=x"], ["A=x", "A=y"], ["A=first\nRUN command"],
                   ["A=tab\there"], ["A=carriage\rreturn"], ["A=nul\x00"],
                   ["A=del\x7f"], ["A=c1\x85"], ["A=bidi\u202e"], ["A=line\u2028"]]
        for values in invalid:
            arguments = [item for value in values for item in ("--runtime-env", value)]
            with self.subTest(values=values), self.assertRaises(SystemExit), \
                    mock.patch.object(build.subprocess, "run", side_effect=AssertionError("Docker must not start")):
                self.parse(arguments)

    def test_common_dockerfile_has_literal_escaped_env_inherited_by_all_roles(self):
        supplied = {"LITERAL": '$HOME ${UNSET:-fallback} $(touch marker) "quote" \\path', "EMPTY": ""}
        generated = build.dockerfile(common_only_plan(), supplied)
        expected = 'ENV LITERAL="\\$HOME \\${UNSET:-fallback} \\$(touch marker) \\"quote\\" \\\\path"'
        self.assertIn(expected + '\nENV EMPTY=""\n', generated)
        self.assertEqual(generated.count("ENV LITERAL="), 1)
        self.assertLess(generated.index(expected), generated.index("FROM common AS essential"))
        for role in build.ROLES:
            self.assertIn("FROM common AS " + role, generated)
        self.assertEqual(build.dockerfile(common_only_plan()), build.dockerfile(common_only_plan(), {}))
        self.assertNotIn("TCMALLOC_STACKTRACE_METHOD", build.dockerfile(common_only_plan()))

    def test_inspect_requires_every_exact_value_including_empty_and_rejects_ambiguity(self):
        supplied = {"VALUE": '$literal "quote" \\path=tail', "EMPTY": ""}
        env = ["PATH=/usr/bin", "VALUE=" + supplied["VALUE"], "EMPTY="]
        self.assertEqual(build.check_runtime_env({"Config": {"Env": env}}, supplied), supplied)
        for image in [{}, {"Config": None}, {"Config": {"Env": None}},
                      {"Config": {"Env": ["VALUE=" + supplied["VALUE"]]}},
                      {"Config": {"Env": ["VALUE=expanded", "EMPTY="]}},
                      {"Config": {"Env": env + ["VALUE=" + supplied["VALUE"]]}}]:
            with self.subTest(image=image), self.assertRaises(build.BuildError):
                build.check_runtime_env(image, supplied)
        self.assertEqual(build.check_runtime_env({}, {}), {})

    def execute_mocked_build(self, output, env, mismatch_role=None, *, extra=(), bundle=False,
                             error=None, fail=(), cleanup_error=None, smoke=False):
        # Test host orchestration/report failure boundaries only; no Docker image
        # or native smoke result is claimed by these mocked commands.
        plan = common_only_plan()
        if bundle:
            plan["roles"]["mgr-modules"] = dict(plan["roles"]["essential"], manifest_archive="manifests/mgr-modules.tar")
        commands = []
        def run(arguments, **kwargs):
            commands.append(arguments)
            if arguments[:3] == ["docker", "rm", "-f"] and cleanup_error:
                raise cleanup_error
            if fail and arguments[:len(fail)] == fail:
                raise build.BuildError("primary failure")
            if arguments[:3] == ["docker", "buildx", "build"]:
                self.assertTrue((Path(arguments[-1]) / "groups/common.tar").is_file())
            if arguments[:2] == ["docker", "create"]:
                return "owned-assembly"
            if arguments[:2] == ["docker", "inspect"]:
                return "0"
            if arguments[:2] == ["docker", "cp"]:
                if arguments[2] == "owned-assembly:/role-output/plan.json":
                    Path(arguments[3]).write_text(json.dumps(plan))
                elif arguments[2].startswith("owned-assembly:/role-output/"):
                    Path(arguments[3]).write_bytes(b"mock payload")
            return ""
        inspected = []
        def inspect(image, _platform=None):
            source = {"Id": "sha256:source", "Os": "linux", "Architecture": "arm64", "Size": 1}
            if image.startswith("source"):
                return source
            role = next(role for role in sorted(plan["roles"], key=len, reverse=True) if image.endswith("-"+role)); inspected.append(role)
            actual = dict(env)
            if role == mismatch_role:
                actual[next(iter(actual))] = "unexpected"
            return dict(source, RootFS={"Layers": ["shared-common", "manifest-" + role]},
                        Config={"Env": ["PATH=/usr/bin"] + [name + "=" + value for name, value in actual.items()]})
        cli = ["build.py", "--source-image", plan["source_image"], "--skip-pull", *([] if smoke else ["--skip-smoke"]),
               "--output-dir", str(output), *extra]
        for name, value in env.items():
            cli += ["--runtime-env", name + "=" + value]
        with mock.patch.object(build.sys, "argv", cli), \
                mock.patch.object(build.shutil, "which", return_value="test-docker"), \
                mock.patch.object(build, "run", side_effect=run), \
                mock.patch.object(build, "inspect_image", side_effect=inspect), \
                mock.patch.object(build.subprocess, "run", side_effect=AssertionError("No subprocess expected")), \
                contextlib.redirect_stdout(io.StringIO()):
            if mismatch_role or error:
                with self.assertRaisesRegex(build.BuildError, error or "differs from requested value"):
                    build.main()
            else:
                build.main()
        return json.loads((output / "build-report.json").read_text()), inspected, commands

    def test_partial_create_uses_reserved_name_for_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            report, _, commands = self.execute_mocked_build(
                Path(directory), {}, fail=["docker", "create"], error="primary failure")
            create = commands[-2]
            self.assertEqual(commands[-1], ["docker", "rm", "-f", create[create.index("--name") + 1]])
            self.assertEqual(report["status"], "failed")

    def test_archive_copy_preserves_primary_and_cleanup_errors(self):
        for cleanup in (build.BuildError("rm failed"), OSError("cannot launch docker")):
            with self.subTest(cleanup=cleanup), tempfile.TemporaryDirectory() as directory:
                report, inspected, commands = self.execute_mocked_build(
                    Path(directory), {"VALUE": "x"}, extra=["--check", "quick"],
                    fail=["docker", "cp", "owned-assembly:/role-output/groups/common.tar"],
                    error="primary failure", cleanup_error=cleanup)
                self.assertEqual(commands[-1], ["docker", "rm", "-f", "owned-assembly"])
                self.assertEqual(report["error"], "primary failure")
                self.assertEqual(report["assembly_container_cleanup_error"], str(cleanup))
                self.assertFalse(inspected)
                self.assertEqual(report["checks"], {"runtime_env": "not_run", "smoke": "skipped",
                                                   "image_check": "not_run"})

    def test_role_failure_after_removal_does_not_remove_twice(self):
        for smoke in (False, True):
            with self.subTest(smoke=smoke), tempfile.TemporaryDirectory() as directory:
                report, inspected, commands = self.execute_mocked_build(
                    Path(directory), {"VALUE": "x"}, mismatch_role="client", smoke=smoke,
                    extra=["--check", "quick"])
                self.assertEqual([c for c in commands if c[:2] == ["docker", "rm"]],
                                 [["docker", "rm", "owned-assembly"]])
                self.assertEqual(inspected, ["essential", "client"])
                self.assertEqual(list(report["images"]), ["essential"])
                self.assertEqual(report["checks"], {"runtime_env": "failed",
                                                   "smoke": "not_run" if smoke else "skipped",
                                                   "image_check": "not_run"})

    def test_checker_receives_requested_or_inferred_platform(self):
        for level, flags in (("quick", ["--platform", "linux/arm64"]), ("full", [])):
            with self.subTest(level=level), tempfile.TemporaryDirectory() as directory:
                output = Path(directory)
                report, _, commands = self.execute_mocked_build(output, {}, extra=["--check", level, *flags])
                tags = {role: report["tags"][role] for role in build.ROLES}
                expected = build.check_command(tags, level, output.resolve() / "image-check",
                                               platform="linux/arm64")
                self.assertEqual(commands[-1], expected)
                self.assertEqual(commands[-1][commands[-1].index("--platform") + 1], "linux/arm64")
                self.assertEqual("--full" in commands[-1], level == "full")

    def test_longest_planned_tag_is_validated_before_any_build(self):
        for bundle, limit in ((False, 118), (True, 116)):
            for length in (limit, limit + 1):
                with self.subTest(bundle=bundle, length=length), tempfile.TemporaryDirectory() as directory:
                    report, inspected, commands = self.execute_mocked_build(
                        Path(directory), {}, extra=["--tag", "a" * length], bundle=bundle,
                        error="exceeds 128" if length > limit else None)
                    if length == limit:
                        role = "mgr-modules" if bundle else "essential"
                        self.assertEqual(len(report["tags"][role].split(":")[-1]), 128)
                        self.assertEqual(report["status"], "passed")
                    else:
                        self.assertFalse(inspected)
                        self.assertFalse(any(c[:3] == ["docker", "buildx", "build"] for c in commands))

    def test_build_report_binds_requested_and_inspected_values_for_all_role_images(self):
        with tempfile.TemporaryDirectory() as directory:
            supplied = {"TCMALLOC_STACKTRACE_METHOD": "generic_fp", "LITERAL": '$HOME "quote" \\path', "EMPTY": ""}
            report, inspected, commands = self.execute_mocked_build(Path(directory), supplied)
            self.assertEqual(inspected, list(build.ROLES))
            self.assertEqual(report["runtime_env"], supplied)
            self.assertEqual(report["checks"]["runtime_env"], "passed")
            for role in build.ROLES:
                self.assertEqual(report["images"][role]["runtime_env"], supplied)
            self.assertFalse(any("--runtime-env" in command or "--env" in command for command in commands))
            # Configuration is in generated image ENV, never host shell arguments.
            self.assertIn("generic_fp", (Path(directory) / "Dockerfile.generated").read_text())

    def test_unsupplied_configuration_keeps_generated_defaults_and_is_not_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            report, inspected, _ = self.execute_mocked_build(Path(directory), {})
            self.assertEqual(inspected, list(build.ROLES))
            self.assertEqual(report["runtime_env"], {})
            self.assertEqual(report["checks"]["runtime_env"], "not_requested")
            generated = (Path(directory) / "Dockerfile.generated").read_text()
            self.assertEqual(generated, build.dockerfile(common_only_plan()))
            self.assertNotIn("TCMALLOC_STACKTRACE_METHOD", generated)

    def test_inspected_mismatch_fails_report_before_remaining_roles_or_smoke(self):
        with tempfile.TemporaryDirectory() as directory:
            report, inspected, _ = self.execute_mocked_build(Path(directory), {"VALUE": "wanted"}, "client")
            self.assertEqual(inspected, ["essential", "client"])
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["checks"]["runtime_env"], "failed")
            self.assertEqual(report["runtime_env"], {"VALUE": "wanted"})
            self.assertNotIn("osd", report["images"])


if __name__ == "__main__":
    unittest.main()
