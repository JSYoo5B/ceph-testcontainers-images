import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from roles import extract


class SourceInputTests(unittest.TestCase):
    def test_plan_archive_cannot_escape_build_context(self):
        for value in ("/groups/common.tar", "groups/../outside.tar", "manifests/common.tar", "groups/common.zip"):
            with self.subTest(value=value), self.assertRaises(extract.BuildError):
                extract.archive_path(value, "groups")

    def test_docker28_inspection_enforces_requested_platform(self):
        original = {"Id": "sha256:fixed", "Os": "linux", "Architecture": "arm64"}
        for requested, succeeds in (("linux/arm64", True), ("linux/amd64", False)):
            with self.subTest(platform=requested), mock.patch.object(extract, "run", side_effect=[
                    json.dumps([original]), extract.BuildError("unknown flag: --platform")]):
                if succeeds:
                    self.assertEqual(extract.inspect_image("mutable:tag", requested), original)
                else:
                    with self.assertRaisesRegex(extract.BuildError, "platform differs"):
                        extract.inspect_image("mutable:tag", requested)

    def test_platform_selection_is_by_fixed_id_and_other_failures_are_preserved(self):
        original = {"Id": "sha256:fixed", "Os": "linux", "Architecture": "arm64"}
        with mock.patch.object(extract, "run", side_effect=[json.dumps([original]),
                extract.BuildError("missing manifest")]) as run, self.assertRaisesRegex(extract.BuildError, "missing"):
            extract.inspect_image("mutable:tag", "linux/arm64")
        self.assertEqual(run.call_args_list[1].args[0][-1], "sha256:fixed")


def common_only_plan():
    return {
        "source_image": "source@sha256:pinned", "oci_architecture": "arm64",
        "ceph_version": "ceph version 20.2.4 test",
        "ordered_groups": ["common"],
        "groups": {"common": {"archive": "groups/common.tar", "members": list(extract.ROLES)}},
        "roles": {role: {"groups": ["common"], "manifest_archive": "manifests/" + role + ".tar",
                         "logical_regular_file_bytes": 1} for role in extract.ROLES},
    }


class RuntimeEnvironmentTests(unittest.TestCase):
    def test_control_characters_never_reach_the_dockerfile(self):
        for value in ("first\nRUN command", "tab\there", "carriage\rreturn", "nul\x00", "del\x7f", "c1\x85",
                      "bidi\u202e", "line\u2028"):
            with self.subTest(value=value), self.assertRaises(extract.BuildError):
                extract.dockerfile(common_only_plan(), {"A": value})

    def test_common_dockerfile_has_literal_escaped_env_inherited_by_all_roles(self):
        supplied = {"LITERAL": '$HOME ${UNSET:-fallback} $(touch marker) "quote" \\path', "EMPTY": ""}
        generated = extract.dockerfile(common_only_plan(), supplied)
        expected = 'ENV LITERAL="\\$HOME \\${UNSET:-fallback} \\$(touch marker) \\"quote\\" \\\\path"'
        self.assertIn(expected + '\nENV EMPTY=""\n', generated)
        self.assertEqual(generated.count("ENV LITERAL="), 1)
        self.assertLess(generated.index(expected), generated.index("FROM common AS essential"))
        for role in extract.ROLES:
            self.assertIn("FROM common AS " + role, generated)
        self.assertEqual(extract.dockerfile(common_only_plan()), extract.dockerfile(common_only_plan(), {}))
        self.assertNotIn("TCMALLOC_STACKTRACE_METHOD", extract.dockerfile(common_only_plan()))

    def test_inspect_requires_every_exact_value_including_empty_and_rejects_ambiguity(self):
        supplied = {"VALUE": '$literal "quote" \\path=tail', "EMPTY": ""}
        env = ["PATH=/usr/bin", "VALUE=" + supplied["VALUE"], "EMPTY="]
        self.assertEqual(extract.check_runtime_env({"Config": {"Env": env}}, supplied), supplied)
        for image in [{}, {"Config": None}, {"Config": {"Env": None}},
                      {"Config": {"Env": ["VALUE=" + supplied["VALUE"]]}},
                      {"Config": {"Env": ["VALUE=expanded", "EMPTY="]}},
                      {"Config": {"Env": env + ["VALUE=" + supplied["VALUE"]]}}]:
            with self.subTest(image=image), self.assertRaises(extract.BuildError):
                extract.check_runtime_env(image, supplied)
        self.assertEqual(extract.check_runtime_env({}, {}), {})


def described(packages="rpm", system="centos 9", version="ceph version 20.2.4 (%s) tentacle" % ("a" * 40), license=True):
    return "\n".join(["packages " + packages, "system " + system, "ceph " + version]
                     + (["license /usr/share/doc/ceph/COPYING"] if license else []))


class SourceDescriptionTests(unittest.TestCase):
    def inspect(self, facts, architecture="amd64", env=()):
        source = {"Id": "sha256:source", "Os": "linux", "Architecture": architecture, "Size": 1, "Config": {"Env": list(env)}}
        report, args = {}, SimpleNamespace(source_image="source", platform=None, runtime_env={})
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(extract, "run", return_value=facts), \
                mock.patch.object(extract, "inspect_image", return_value=source):
            extract.inspect_source(args, Path(directory), report)
        return report, args.runtime_env

    def test_the_image_itself_names_its_packages_base_and_release(self):
        for packages, system, backend, base in (("rpm", "centos 9", "rpm", "official"), ("dpkg", "ubuntu 24.04", "deb", "ubuntu24.04"),
                                                ("dpkg", "debian 12", "deb", "debian12"), ("apk", "alpine 3.24.1", "apk", "alpine3.24")):
            with self.subTest(system=system):
                source = self.inspect(described(packages, system))[0]["source"]
                self.assertEqual((source["backend"], source["base"], source["release"]), (backend, base, "20.2.4"))
        for facts in ("system ubuntu 24.04", described(version=""), described(packages="other")):
            with self.subTest(facts=facts), self.assertRaisesRegex(extract.BuildError, "installed Ceph"):
                self.inspect(facts)

    def test_only_affected_official_arm64_releases_change_the_stack_unwinder(self):
        for patch in (0, 1, 2, 4, 5, 6, 7, 8):
            version = "ceph version 18.2.%d (%s) reef" % (patch, "a" * 40)
            for architecture in ("amd64", "arm64"):
                for packages, system in (("rpm", "centos 9"), ("dpkg", "debian 12")):
                    with self.subTest(patch=patch, architecture=architecture, packages=packages):
                        _, env = self.inspect(described(packages, system, version), architecture)
                        affected = packages == "rpm" and architecture == "arm64" and patch >= 4
                        self.assertEqual(env, {"TCMALLOC_STACKTRACE_METHOD": "generic_fp"} if affected else {})

    def test_a_missing_license_is_restored_for_a_verified_build_only(self):
        records = json.loads((extract.HERE / "ceph-licenses.json").read_text())["releases"]
        for release, record in records.items():
            version = "ceph version %s (%s) name" % (release, record["commit"])
            self.assertEqual(self.inspect(described(version=version, license=False))[0]["ceph_license"], record)
            self.assertNotIn("ceph_license", self.inspect(described(version=version))[0])
        for version in ("ceph version 1.2.3 (%s)" % ("a" * 40), "ceph version %s (%s)" % (release, "a" * 40)):
            with self.subTest(version=version), self.assertRaises(ValueError):
                self.inspect(described(version=version, license=False))

    def test_a_source_is_pulled_only_when_it_is_missing_for_the_platform(self):
        source = {"Id": "sha256:source"}
        for found, pulls in (([source], []), ([extract.BuildError("missing"), source],
                                              [["docker", "pull", "--platform", "linux/arm64", "source"]])):
            with self.subTest(pulls=pulls), mock.patch.object(extract, "inspect_image", side_effect=found), \
                    mock.patch.object(extract, "run") as run:
                self.assertEqual(extract.local_image("source", "linux/arm64", None), source)
                self.assertEqual([call.args[0] for call in run.call_args_list], pulls)


class ExtractionReportTests(unittest.TestCase):
    def extract(self, output, env=None, *, mismatch=None, bundle=False, name=None, error=None, fail=(), cleanup_error=None):
        # Host orchestration and its report only: no Docker image or native
        # smoke result is claimed by these mocked commands.
        env, plan = env or {}, common_only_plan()
        if bundle:
            plan["roles"]["mgr-modules"] = dict(plan["roles"]["essential"], manifest_archive="manifests/mgr-modules.tar")
        commands, inspected = [], []

        def run(arguments, **_):
            commands.append(arguments)
            if arguments[:3] == ["docker", "rm", "-f"] and cleanup_error:
                raise cleanup_error
            if fail and arguments[:len(fail)] == fail:
                raise extract.BuildError("primary failure")
            if arguments[:3] == ["docker", "buildx", "build"]:
                self.assertTrue((Path(arguments[-1]) / "groups/common.tar").is_file())
            if arguments[:2] == ["docker", "create"]:
                return "owned-assembly"
            if arguments[:2] == ["docker", "inspect"]:
                return "0"
            if arguments[:2] == ["docker", "run"] and extract.DESCRIBE in arguments:
                return described()
            if arguments[:2] == ["docker", "cp"]:
                if arguments[2] == "owned-assembly:/role-output/plan.json":
                    Path(arguments[3]).write_text(json.dumps(plan))
                elif arguments[2].startswith("owned-assembly:/role-output/"):
                    Path(arguments[3]).write_bytes(b"mock payload")
            return ""

        def inspect(image, _platform=None):
            source = {"Id": "sha256:source", "Os": "linux", "Architecture": "arm64", "Size": 1,
                      "Config": {"Env": ["PATH=/usr/bin", "OTHER=x"] + [key + "=" + value for key, value in env.items()]}}
            if image.startswith("source"):
                return source
            role = next(role for role in sorted(plan["roles"], key=len, reverse=True) if image.endswith("-" + role))
            inspected.append(role)
            actual = dict.fromkeys(env, "unexpected") if role == mismatch else env
            return dict(source, RootFS={"Layers": ["shared-common", "manifest-" + role]},
                        Config={"Env": ["PATH=/usr/bin"] + [key + "=" + value for key, value in actual.items()]})

        with mock.patch.object(extract.shutil, "which", return_value="test-docker"), \
                mock.patch.object(extract, "run", side_effect=run), \
                mock.patch.object(extract, "inspect_image", side_effect=inspect), \
                mock.patch.object(extract, "mgr_modules", return_value=None), \
                mock.patch.object(extract.subprocess, "run", side_effect=AssertionError("No subprocess expected")), \
                contextlib.redirect_stdout(io.StringIO()):
            if error:
                with self.assertRaisesRegex(extract.BuildError, error):
                    extract.extract(plan["source_image"], None, name, output)
            else:
                extract.extract(plan["source_image"], None, name, output)
        return json.loads((output / "build-report.json").read_text()), inspected, commands

    def test_the_default_name_states_the_base_and_the_release(self):
        with tempfile.TemporaryDirectory() as directory:
            report, _, commands = self.extract(Path(directory))
            self.assertEqual(report["tags"], {role: "ceph-testcontainers:official-20.2.4-" + role for role in extract.ROLES})
            self.assertEqual((report["status"], report["checks"]), ("passed", {"runtime_env": "not_requested", "smoke": "passed"}))
            self.assertFalse([command for command in commands if "--push" in command])

    def test_the_size_of_each_role_is_shown_next_to_its_source(self):
        report = {"source": {"local_size_bytes": 2000000000}, "images": {"client": {"local_size_bytes": 500000000}}}
        self.assertEqual([line.split() for line in extract.size_lines(report)],
                         [["source", "2000.0", "MB", "100.0%"], ["client", "500.0", "MB", "25.0%"]])

    def test_a_used_output_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(extract.shutil, "which", return_value="docker"):
            (Path(directory) / "file").touch()
            with self.assertRaisesRegex(extract.BuildError, "must be empty"):
                extract.extract("source", output_dir=Path(directory))

    def test_partial_create_uses_reserved_name_for_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            report, _, commands = self.extract(Path(directory), fail=["docker", "create"], error="primary failure")
            create = commands[-2]
            self.assertEqual(commands[-1], ["docker", "rm", "-f", create[create.index("--name") + 1]])
            self.assertEqual(report["status"], "failed")

    def test_archive_copy_preserves_primary_and_cleanup_errors(self):
        for cleanup in (extract.BuildError("rm failed"), OSError("cannot launch docker")):
            with self.subTest(cleanup=cleanup), tempfile.TemporaryDirectory() as directory:
                report, inspected, commands = self.extract(
                    Path(directory), fail=["docker", "cp", "owned-assembly:/role-output/groups/common.tar"],
                    error="primary failure", cleanup_error=cleanup)
                self.assertEqual(commands[-1], ["docker", "rm", "-f", "owned-assembly"])
                self.assertEqual(report["error"], "primary failure")
                self.assertEqual(report["assembly_container_cleanup_error"], str(cleanup))
                self.assertFalse(inspected)
                self.assertEqual(report["checks"]["smoke"], "not_run")

    def test_the_ceph_environment_of_the_source_reaches_every_role(self):
        supplied = {"TCMALLOC_STACKTRACE_METHOD": "generic_fp", "CEPH_ARGS": '--log "quote" \\path'}
        with tempfile.TemporaryDirectory() as directory:
            report, inspected, _ = self.extract(Path(directory), supplied)
            self.assertEqual(inspected, list(extract.ROLES))
            self.assertEqual((report["runtime_env"], report["checks"]["runtime_env"]), (supplied, "passed"))
            for role in extract.ROLES:
                self.assertEqual(report["images"][role]["runtime_env"], supplied)
            self.assertNotIn("OTHER", (Path(directory) / "Dockerfile.generated").read_text())

    def test_a_role_without_the_environment_fails_before_the_remaining_roles_and_smoke(self):
        with tempfile.TemporaryDirectory() as directory:
            report, inspected, commands = self.extract(Path(directory), {"CEPH_ARGS": "wanted"}, mismatch="client",
                                                       error="differs from requested value")
            # The assembly container was already removed, and is not removed twice.
            self.assertEqual([c for c in commands if c[:2] == ["docker", "rm"]], [["docker", "rm", "owned-assembly"]])
            self.assertEqual((inspected, list(report["images"])), (["essential", "client"], ["essential"]))
            self.assertEqual((report["status"], report["checks"]), ("failed", {"runtime_env": "failed", "smoke": "not_run"}))

    def test_longest_planned_tag_is_validated_before_any_build(self):
        for bundle, limit in ((False, 118), (True, 116)):
            for length in (limit, limit + 1):
                with self.subTest(bundle=bundle, length=length), tempfile.TemporaryDirectory() as directory:
                    report, inspected, commands = self.extract(
                        Path(directory), name="localhost:5000/ceph:" + "a" * length, bundle=bundle,
                        error="exceeds 128" if length > limit else None)
                    if length == limit:
                        role = "mgr-modules" if bundle else "essential"
                        self.assertEqual(len(report["tags"][role].split(":")[-1]), 128)
                        self.assertEqual(report["status"], "passed")
                    else:
                        self.assertFalse(inspected)
                        self.assertFalse(any(c[:3] == ["docker", "buildx", "build"] for c in commands))
        for name in ("no-tag", "localhost:5000/no-tag", ":tag"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                self.extract(Path(directory), name=name, error="REPOSITORY:TAG")


if __name__ == "__main__":
    unittest.main()
