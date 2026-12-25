import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from check import role_check


class ImageContractTests(unittest.TestCase):
    def test_bad_roles_references_and_duplicates_are_rejected(self):
        for values in (["control"], ["mon=image"], ["all="], ["all= "],
                       ["all=--help"], ["all=first", "all=second"]):
            with self.subTest(values=values), self.assertRaises(role_check.CheckError):
                role_check.image_arguments(values)
        self.assertEqual(role_check.image_arguments(["all=repo/ceph:v1@sha256:abc"]),
                         {"all": "repo/ceph:v1@sha256:abc"})

    def test_a_scenario_runs_with_every_topology_of_the_supplied_images(self):
        with self.assertRaisesRegex(role_check.CheckError, "rbd-snapshot-mirror scenario needs .*: client, essential, rbd-aux$"):
            role_check.runtime_sets({"essential": "e", "client": "c"}, "rbd-snapshot-mirror")
        with self.assertRaisesRegex(role_check.CheckError, "^Unknown image role$"):
            role_check.runtime_sets({"control": "control", "osd": "osd"}, "rbd")
        # A scenario needs only its own roles.
        self.assertEqual(role_check.runtime_sets({"essential": "e", "client": "c"}, "rbd"),
                         {"mixed": {"essential": "e", "client": "c"}})
        images = {role: role for role in role_check.ROLES}
        sets = role_check.runtime_sets(images, "rbd")
        baseline = {role: role for role in role_check.contract.ROLES}
        self.assertEqual(sets["mixed"], baseline)
        self.assertEqual(set(sets["all"].values()), {"all"})
        # mgr-modules replaces only the MGR image of the mixed roles.
        self.assertEqual(sets["mgr-modules"], dict(baseline, **{"mgr-modules": "mgr-modules"}))
        self.assertEqual(set(sets), {"mixed", "all", "mgr-modules"})
        # Without its baseline roles mgr-modules has no topology of its own.
        with self.assertRaises(role_check.CheckError):
            role_check.runtime_sets({"mgr-modules": "m"}, "cephfs")

    def test_requested_mgr_modules_are_validated_and_reach_only_the_mgr_probe(self):
        for name in ("bad-name", "1st", "a.b", ""):
            with self.subTest(name=name), self.assertRaisesRegex(role_check.CheckError, "Invalid MGR module"):
                role_check.check("mgr-modules", "m", mgr_modules=[name])
        with self.assertRaisesRegex(role_check.CheckError, "Only the mgr-modules role"):
            role_check.check("essential", "e", mgr_modules=["dashboard"])
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            return ""
        started = mock.Mock(stdout="COMPLETE\tmgr-modules\nCHECK\tpassed\tx\nVERSION\tceph-mgr\t"
                                   "ceph version 20.2.4 (abc) tentacle (stable)\n", stderr="", returncode=0)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(role_check, "run", side_effect=run), \
                mock.patch.object(role_check.subprocess, "run", return_value=started):
            for role in ("mgr-modules", "essential"):
                image = {"image_id": "sha256:" + "1" * 64, "platform": "linux/amd64"}
                role_check.probe_image(role, image, ["my_custom", "volumes"], Path(folder))
                create = next(c for c in reversed(commands) if c[:2] == ["docker", "create"])
                tail = create[create.index("--") + 1:]
                if role == "mgr-modules":
                    self.assertEqual(tail, ["mgr-modules", "my_custom", "volumes"])
                    self.assertEqual(image["requested_mgr_modules"], ["my_custom", "volumes"])
                else:
                    self.assertEqual(tail, ["essential"])
                    self.assertNotIn("requested_mgr_modules", image)

    def test_multiarch_probe_uses_runnable_index_id_without_resolving_tag_twice(self):
        root_id = "sha256:" + "1" * 64
        child_id = "sha256:" + "2" * 64
        original = {"Id": root_id, "Os": "linux", "Architecture": "arm64", "RepoDigests": ["repo@" + root_id]}
        selected = dict(original, Id=child_id)
        with mock.patch.object(role_check, "run", side_effect=[json.dumps([original]), json.dumps([selected])]) as run:
            image = role_check.inspect_image("mutable:tag", "linux/arm64")
        self.assertEqual(image["image_id"], root_id)
        self.assertEqual(image["platform_image_id"], child_id)
        self.assertEqual(run.call_args_list[1].args[0][-1], root_id)

    def test_missing_inspect_identity_and_platform_are_reported_as_errors(self):
        for metadata in ([], [{}], [{"Id": "bad", "Os": "linux", "Architecture": "arm64"}]):
            with self.subTest(metadata=metadata), mock.patch.object(role_check, "run", return_value=json.dumps(metadata)), \
                    self.assertRaises(role_check.CheckError):
                role_check.inspect_image("image", None)

    def test_docker28_fallback_still_rejects_platform_mismatch(self):
        original = {"Id": "sha256:" + "1" * 64, "Os": "linux", "Architecture": "arm64"}
        for requested, succeeds in (("linux/arm64", True), ("linux/amd64", False)):
            with self.subTest(platform=requested), mock.patch.object(role_check, "run", side_effect=[
                    json.dumps([original]), role_check.CheckError("unknown flag: --platform")]):
                if succeeds:
                    self.assertEqual(role_check.inspect_image("image", requested)["platform"], requested)
                else:
                    with self.assertRaisesRegex(role_check.CheckError, "mismatched"):
                        role_check.inspect_image("image", requested)

    def test_platform_inspection_errors_other_than_unsupported_flag_are_not_hidden(self):
        original = {"Id": "sha256:" + "1" * 64, "Os": "linux", "Architecture": "arm64"}
        with mock.patch.object(role_check, "run", side_effect=[json.dumps([original]),
                role_check.CheckError("missing platform manifest")]), self.assertRaisesRegex(role_check.CheckError, "missing"):
            role_check.inspect_image("image", "linux/arm64")

    def test_control_import_and_binary_failures_remain_in_report(self):
        checks, versions = role_check.parse_probe("CHECK\tfailed\tversion:ceph-mon\nCHECK\tfailed\tpython-bindings\n")
        self.assertEqual([item["status"] for item in checks], ["failed", "failed"])
        self.assertEqual(versions, {})

    def test_no_checks_or_version_and_inconsistent_versions_cannot_pass(self):
        for output in ("", "CHECK\tpassed\tshell\n",
                       "CHECK\tpassed\tshell\nVERSION\tceph\tunrecognized\n",
                       "CHECK\tpassed\tshell\nVERSION\tceph\tceph version 20.2.4 (abc)\n"
                       "VERSION\trbd\tceph version 19.2.3 (def)\n"):
            with self.subTest(output=output), self.assertRaises(role_check.CheckError):
                role_check.parse_probe(output)

    def test_timeout_removes_the_owned_probe_container(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            image = {"platform": "linux/arm64", "image_id": "sha256:resolved"}
            with mock.patch.object(role_check, "run", return_value="container") as run, \
                    mock.patch.object(role_check.subprocess, "run", side_effect=subprocess.TimeoutExpired(
                        "docker start", 1, output=b"partial log")), self.assertRaises(role_check.CheckError):
                role_check.probe_image("all", image, [], output)
            calls = [call.args[0] for call in run.call_args_list]
            self.assertEqual(calls[0][-4:], ["sha256:resolved", "-s", "--", "all"])
            self.assertEqual(calls[1][:3], ["docker", "rm", "--force"])
            self.assertEqual(calls[1][3], calls[0][3])
            self.assertEqual((output / "all.log").read_text(), "partial log")
            self.assertEqual(image["status"], "failed")

    def test_incomplete_probe_with_exit_zero_cannot_pass(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(role_check, "run", return_value="container"), \
                mock.patch.object(role_check.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, "CHECK\tpassed\tshell\nVERSION\tceph\tceph version 20.2.4 (abc)\n", "")):
            image = {"platform": "linux/arm64", "image_id": "fixed"}
            role_check.probe_image("essential", image, [], Path(temporary))
        self.assertEqual(image["status"], "failed")
        self.assertIn("did not finish", image["error"])

    def test_main_uses_fixed_ids_and_preserves_runtime_failure(self):
        for runtime_fails in (False, True):
            with self.subTest(runtime_fails=runtime_fails), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary)
                def inspect(reference, platform):
                    return {"image_id": "sha256:fixed", "platform": "linux/arm64", "reference": reference}
                def probe(role, image, mgr_modules, output):
                    image.update({"status": "passed", "versions": {
                        "ceph": {"release": "20.2.4", "commit": "abc"}}})
                def run(images, scenarios, output, log):
                    self.assertEqual(set(images.values()), {"sha256:fixed"})
                    self.assertEqual(scenarios, ["rgw-multisite"])
                    return {name: {"status": "failed" if runtime_fails else "passed"} for name in scenarios}
                with mock.patch.object(role_check.shutil, "which", return_value="installed"), \
                        mock.patch.object(role_check, "inspect_image", side_effect=inspect), \
                        mock.patch.object(role_check, "probe_image", side_effect=probe), \
                        mock.patch.object(role_check.suite, "run", side_effect=run), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code = role_check.test("rgw-multisite", ["all=mutable"], output=output)
                report = json.loads((output / "check-report.json").read_text())
                expected = "failed" if runtime_fails else "passed"
                self.assertEqual(code, 1 if runtime_fails else 0)
                self.assertEqual(report["level"], "functional")
                self.assertEqual(report["scenarios"], expected)
                self.assertEqual(report["functional"]["all"]["status"], expected)
                self.assertEqual(report["functional"]["all"]["failed"], ["rgw-multisite"] if runtime_fails else [])
                self.assertEqual(report["preflight"], "passed")

    def test_mixed_platforms_stop_before_starting_any_container(self):
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(role_check.shutil, "which", return_value="docker"), \
                mock.patch.object(role_check, "probe_image") as probe, \
                mock.patch.object(role_check, "inspect_image", side_effect=[
                    {"platform": "linux/arm64"}, {"platform": "linux/amd64"}]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = role_check.test("rbd", ["essential=a", "client=b"], output=Path(temporary))
            report = json.loads((Path(temporary) / "check-report.json").read_text())
        probe.assert_not_called()
        self.assertEqual(code, 1)
        self.assertEqual(report["preflight"], "failed")
        self.assertEqual(report["scenarios"], "not_run")

    def test_existing_report_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = Path(temporary) / "check-report.json"
            report.write_text("previous evidence")
            with mock.patch.object(role_check.shutil, "which", return_value="docker"), \
                    self.assertRaises(role_check.CheckError):
                role_check.check("all", "image", output=Path(temporary))
            self.assertEqual(report.read_text(), "previous evidence")

    def test_missing_and_loading_failures_remain_distinct(self):
        checks, _ = role_check.parse_probe(
            "CHECK\tfailed\tpath:cryptsetup\nFAILURE\tmissing_file\tpath:cryptsetup\n"
            "CHECK\tfailed\tclass-load:hello\nFAILURE\tloading_failure\tclass-load:hello\n")
        self.assertEqual([item["failure_kind"] for item in checks], ["missing_file", "loading_failure"])
        self.assertEqual(checks[1]["failure_stage"], "quick:class-load:hello")

    def test_missing_supported_dependency_fails_without_running_functional(self):
        with tempfile.TemporaryDirectory() as temporary:
            def probe(role, image, mgr_modules, output):
                image.update(status="failed", checks=[{"name": "path:cryptsetup", "status": "failed",
                    "failure_kind": "missing_file"}], versions={})
            with mock.patch.object(role_check.shutil, "which", return_value="docker"), \
                    mock.patch.object(role_check, "inspect_image", return_value={"platform": "linux/arm64", "reference": "image"}), \
                    mock.patch.object(role_check, "probe_image", side_effect=probe), \
                    mock.patch.object(role_check.suite, "run") as functional, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = role_check.test("rbd-encryption", ["all=image"], output=Path(temporary))
            functional.assert_not_called()
            report = json.loads((Path(temporary) / "check-report.json").read_text())
        self.assertEqual(code, 1)
        self.assertEqual(report["level"], "functional")
        self.assertEqual(report["scenarios"], "not_run")


class RequirementLineTests(unittest.TestCase):
    """What a reader sees of a probe."""

    def lines(self, output, role):
        return [role_check.result_line(item, role) for item in role_check.parse_checks(output)[0]]

    def test_a_failure_names_what_is_missing_and_the_role_that_needs_it(self):
        output = ("ROLES\tclient\nCHECK\tpassed\tpath:rbd\n"
                  "CHECK\tfailed\tpath:cryptsetup\nFAILURE\tmissing_file\tpath:cryptsetup\n"
                  "librbd.so.1: cannot open shared object file\n"
                  "CHECK\tfailed\tlibrary-present:rbd\nFAILURE\tmissing_file\tlibrary-present:rbd\n"
                  "ROLES\tessential\nTraceback (most recent call last):\n  import x\n"
                  "ModuleNotFoundError: No module named 'x'\n"
                  "CHECK\tfailed\tcontrol-python\nFAILURE\tquick_failure\tcontrol-python\n")
        self.assertEqual(self.lines(output, "all"), [
            "PASS  path:rbd",
            "FAIL  path:cryptsetup: command cryptsetup is missing, needed by client",
            "FAIL  library-present:rbd: library rbd is missing, needed by client"
            " (librbd.so.1: cannot open shared object file)",
            "FAIL  control-python: quick failure, needed by essential (ModuleNotFoundError: No module named 'x')"])
        # The image of one role failed that role, whatever else needs the tool.
        self.assertIn("needed by rgw", self.lines(output, "rgw")[1])

    def test_a_record_after_an_unfinished_line_is_not_lost(self):
        checks, _ = role_check.parse_checks("warning without newlineCHECK\tfailed\tshell\n")
        self.assertEqual([(item["name"], item["detail"]) for item in checks], [("shell", "warning without newline")])

    def test_the_verdict_follows_the_requirements(self):
        for output, code in (("CHECK\tpassed\tshell\n", 0),
                             ("CHECK\tfailed\tpath:ceph\nFAILURE\tmissing_file\tpath:ceph\n", 1),
                             ("CHECK\tpassed\tshell\n", 1)):
            output += "VERSION\tceph\tceph version 20.2.4 (abc)\nCOMPLETE\tessential\n"
            printed = io.StringIO()
            with self.subTest(output=output, code=code), tempfile.TemporaryDirectory() as temporary, \
                    mock.patch.object(role_check.shutil, "which", return_value="docker"), \
                    mock.patch.object(role_check, "run", return_value=""), \
                    mock.patch.object(role_check, "inspect_image", return_value={
                        "platform": "linux/arm64", "reference": "mine", "image_id": "fixed"}), \
                    mock.patch.object(role_check.subprocess, "run",
                                      return_value=subprocess.CompletedProcess([], code, output, "")), \
                    contextlib.redirect_stdout(printed):
                self.assertEqual(role_check.check("essential", "mine", output=Path(temporary)), code)
            lines = printed.getvalue().splitlines()
            self.assertEqual(lines[-1], "FAILED: essential mine: Requirements not met: essential" if code
                             else "PASSED: essential mine")
            self.assertEqual(any(line.startswith("FAIL  ") for line in lines), bool(code))

    def test_every_check_of_the_all_role_names_its_roles(self):
        # A ROLES record precedes the first check, so no later one lacks it.
        script = (role_check.HERE / "check-runtime.sh").read_text()
        self.assertLess(script.index("printf 'ROLES"), script.index('    check "path:$utility"'))
        named = set(", ".join(re.findall(r"ROLES\\t([^\\']+)", script)).split(", "))
        self.assertEqual(named, set(role_check.contract.ROLES) | {"every role"})


class LibraryDiagnosticTests(unittest.TestCase):
    """Runs the client library block with a substituted loader and renders it."""

    def lines(self, error):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        marker = "python3 - \"$role\" <<'PY' || failed=1\n"
        block = script[script.index(marker) + len(marker):]
        loader = ("import ctypes, ctypes.util\nctypes.util.find_library = lambda name: None\n"
                  "def load(name, mode=None):\n"
                  "    if name == 'librbd.so.1':\n        raise OSError(%r)\n"
                  "    return type('Library', (), {'__getattr__': lambda self, symbol: symbol})()\n"
                  "ctypes.CDLL = load\n" % error)
        with tempfile.TemporaryDirectory() as temporary:
            rados = Path(temporary) / "rados"
            rados.write_text("#!/bin/sh\necho --striper\n")
            rados.chmod(0o755)
            result = subprocess.run([sys.executable, "-c", loader + block[:block.index("\nPY\n")], "client"],
                                    env=dict(os.environ, PATH=temporary + os.pathsep + os.environ["PATH"]),
                                    capture_output=True, text=True, timeout=60)
        checks, _ = role_check.parse_checks(result.stdout)
        return [role_check.result_line(item, "client") for item in checks if item["name"].endswith(":rbd")]

    def test_a_missing_dependency_is_named_by_the_check_that_fails(self):
        error = "libboost_thread.so.1: cannot open shared object file: No such file or directory"
        self.assertEqual(self.lines(error), [
            "PASS  library-present:rbd",
            "FAIL  library-load:rbd: loading failure, needed by client (" + error + ")"])

    def test_an_absent_library_is_named_directly(self):
        error = "librbd.so.1: cannot open shared object file: No such file or directory"
        self.assertEqual(self.lines(error), [
            "FAIL  library-present:rbd: library rbd is missing, needed by client (" + error + ")"])


class ProbeStartTests(unittest.TestCase):
    NO_SHELL = ('Error response from daemon: failed to create task for container: exec: "/bin/sh": '
                "stat /bin/sh: no such file or directory\nError: failed to start containers: probe\n")

    def verdict(self, stderr):
        printed = io.StringIO()
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.object(role_check.shutil, "which", return_value="docker"), \
                mock.patch.object(role_check, "run", return_value=""), \
                mock.patch.object(role_check, "inspect_image", return_value={
                    "platform": "linux/arm64", "reference": "mine", "image_id": "fixed"}), \
                mock.patch.object(role_check.subprocess, "run",
                                  return_value=subprocess.CompletedProcess([], 1, "", stderr)), \
                contextlib.redirect_stdout(printed):
            self.assertEqual(role_check.check("rgw", "mine", output=Path(temporary)), 1)
            report = json.loads((Path(temporary) / "check-report.json").read_text())
        return printed.getvalue().splitlines()[-1], report["images"]["rgw"]["failure_kind"]

    def test_a_missing_shell_is_named(self):
        line, kind = self.verdict(self.NO_SHELL)
        self.assertTrue(line.startswith("FAILED: rgw mine: command sh is missing"), line)
        self.assertIn("stat /bin/sh: no such file or directory", line)
        self.assertEqual(kind, "missing_file")

    def test_another_start_error_is_not_a_missing_shell(self):
        for error in ("Error response from daemon: no space left on device",
                      "exec /bin/sh: exec format error",
                      "Error response from daemon: network none not found"):
            with self.subTest(error=error):
                line, kind = self.verdict(error + "\n")
                self.assertEqual(line, "FAILED: rgw mine: The probe did not start (exit 1): " + error)
                self.assertEqual(kind, "checker_failure")


class ControlProbeTests(unittest.TestCase):
    def test_missing_bootstrap_tools_and_control_python_fail(self):
        script = role_check.runtime_script()
        definitions = script[script.index("check() {"):script.index("for utility in sh mkdir")]
        gating = script[script.index("core=false"):script.index("version() {")]
        block = script[script.index("essential_utilities="):script.index("    check path:python3")]
        program = ("role=essential\nfailed=0\nwork=/unused\nPATH=/nonexistent\n" + definitions +
                   gating + block + "fi\nexit $failed\n")
        result = subprocess.run(["sh", "-c", program], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        for tool in ("grep", "tr", "ls", "mv", "stat", "readlink", "ceph-conf"):
            self.assertIn("FAILURE\tmissing_file\tpath:" + tool, result.stdout)
        for probe in ("control-python", "python-supervisor", "control-stat", "runtime-readlink",
                      "stretch-tempdir", "stretch-crush", "checkpoint-copy"):
            self.assertIn("CHECK\tfailed\t" + probe, result.stdout)

    def test_role_requirements(self):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        self.assertNotIn("pgrep", script)
        gating = script[script.index("core=false"):script.index("version() {")]
        block = script[script.index("essential_utilities="):script.index("    check path:python3")]
        for role in role_check.ROLES:
            program = 'check() { echo "$1"; }\nrole=$1\nwork=/tmp\n' + gating + block + "fi\n"
            names = subprocess.check_output(["sh", "-c", program, "sh", role], text=True).split()
            self.assertIn("path:ceph-conf", names)
            self.assertIn("version:ceph-conf", names)
            self.assertEqual("python-supervisor" in names, role != "mgr-modules")
            self.assertEqual("control-python" in names, role in ("essential", "all"))
            for probe in ("stretch-tempdir", "stretch-crush", "checkpoint-copy"):
                self.assertEqual(names.count(probe), int(role in ("essential", "all")))
            self.assertEqual(names.count("keyring-move"), int(role in ("cephfs", "rgw", "all")))
            self.assertEqual(names.count("runtime-move"), int(role in ("essential", "rgw", "mgr-modules", "all")))
            if role == "essential":
                for tool in ("grep", "tr", "ls", "mv", "stat", "readlink"):
                    self.assertIn("path:" + tool, names)
            if role == "rgw":
                self.assertIn("path:mv", names)
                self.assertIn("path:readlink", names)


class ParentCachePluginProbeTests(unittest.TestCase):
    """Runs the control probe's Python block against a stub plugin directory."""

    def run_probe(self, plugin, role="all", lookup=True):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        start = script.index("python3 - \"$role\" <<'PY' || failed=1\n") + len("python3 - \"$role\" <<'PY' || failed=1\n")
        block = script[start:script.index("\nPY\n", start)]
        with tempfile.TemporaryDirectory() as temporary:
            plugin_dir = Path(temporary) / "plugins"
            (plugin_dir / "librbd").mkdir(parents=True)
            if plugin is not None:
                plugin(plugin_dir / "librbd" / "libceph_librbd_parent_cache.so", Path(temporary))
            bin_dir = Path(temporary) / "bin"
            bin_dir.mkdir()
            stub = bin_dir / "ceph-conf"
            stub.write_text("#!/bin/sh\necho 'did not load config file' >&2\necho %s\n" % plugin_dir)
            if not lookup:
                stub.write_text("#!/bin/sh\necho /wrong\nexit 1\n")
            stub.chmod(0o755)
            environment = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"])
            result = subprocess.run([sys.executable, "-c", block, role], env=environment,
                                    capture_output=True, text=True, timeout=60)
        return [line for line in result.stdout.splitlines() if "rbd-parent-cache" in line or
                (not lookup and "config:plugin_dir" in line)]

    def test_failed_lookup_is_not_a_missing_plugin(self):
        for role in ("all", "rbd-aux"):
            self.assertEqual(self.run_probe(None, role, False), [
                "CHECK\tfailed\tconfig:plugin_dir", "FAILURE\tquick_failure\tconfig:plugin_dir"])

    @staticmethod
    def compiled(source):
        def build(path, temporary):
            compiler = shutil.which("cc")
            if compiler is None:
                raise unittest.SkipTest("the host has no C compiler")
            (temporary / "plugin.c").write_text(source)
            subprocess.run([compiler, "-shared", "-fPIC", "-o", str(path), str(temporary / "plugin.c")], check=True)
        return build

    def test_loadable_plugin_passes(self):
        lines = self.run_probe(self.compiled(
            "const char *__ceph_plugin_version(void) { return \"x\"; }\n"
            "int __ceph_plugin_init(void *c, const char *t, const char *n) { return 0; }\n"))
        self.assertEqual(lines, ["CHECK\tpassed\tlibrary-present:rbd-parent-cache",
                                 "CHECK\tpassed\tlibrary-load:rbd-parent-cache"])

    def test_auxiliary_plugin_probe_does_not_need_a_manager_binary(self):
        lines = self.run_probe(None, role="rbd-aux")
        self.assertIn("CHECK\tfailed\tlibrary-present:rbd-parent-cache", lines)

    def test_missing_plugin_is_a_missing_file(self):
        lines = self.run_probe(None)
        self.assertEqual(lines, ["CHECK\tfailed\tlibrary-present:rbd-parent-cache",
                                 "FAILURE\tmissing_file\tlibrary-present:rbd-parent-cache"])

    def test_unloadable_or_incomplete_plugin_is_a_loading_failure(self):
        for name, plugin in {
            "not a library": lambda path, temporary: path.write_text("not a library"),
            "no entry points": self.compiled("int unrelated(void) { return 0; }\n"),
        }.items():
            with self.subTest(name):
                lines = self.run_probe(plugin)
                self.assertEqual(lines, ["CHECK\tpassed\tlibrary-present:rbd-parent-cache",
                                         "CHECK\tfailed\tlibrary-load:rbd-parent-cache",
                                         "FAILURE\tloading_failure\tlibrary-load:rbd-parent-cache"])


class CephfsRecoveryToolQuickCheckTests(unittest.TestCase):
    """Runs the role gating and the cephfs-journal-tool check with a recording check()."""

    def checks(self, role):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        gating = script[script.index("core=false\n"):script.index("version() {")]
        tail = script[script.index('if "$fstools"; then\n    check version'):script.index("printf 'COMPLETE")]
        program = 'role=$1\ncheck() { echo "$1"; }\n' + gating + tail
        result = subprocess.run(["/bin/sh", "-c", program, "sh", role], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def test_only_cephfs_and_all_check_the_tool(self):
        for role in ("cephfs", "all"):
            for tool in ("cephfs-journal-tool", "cephfs-data-scan", "cephfs-table-tool"):
                self.assertIn("version:" + tool, self.checks(role), role)
        for role in ("essential", "client", "rbd-aux", "rgw"):
            self.assertNotIn("version:cephfs-journal-tool", self.checks(role), role)

    def test_check_failure_is_reported_as_a_loading_failure(self):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        self.assertIn("library-load:*|class-load:*) kind=loading_failure", script)


class BlueStoreToolQuickCheckTests(unittest.TestCase):
    """Runs the role gating and the OSD version checks with a recording check()."""

    def checks(self, role):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        gating = script[script.index("core=false\n"):script.index("version() {")]
        start = script.index('if "$osd"; then\n')
        end = script.index("\n", script.index("check version:ceph-bluestore-tool", start)) + 1
        program = 'role=$1\ncheck() { echo "$1"; }\n' + gating + script[start:end] + "fi\n"
        result = subprocess.run(["/bin/sh", "-c", program, "sh", role], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def test_only_essential_and_all_check_the_tool(self):
        for role in ("essential", "all"):
            self.assertIn("version:ceph-bluestore-tool", self.checks(role), role)
        for role in ("client", "cephfs", "rbd-aux", "rgw"):
            self.assertNotIn("version:ceph-bluestore-tool", self.checks(role), role)


class OfflineStoreQuickCheckTests(unittest.TestCase):
    def test_essential_and_all_check_every_store_tool(self):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        gating = script[script.index("core=false\n"):script.index("version() {")]
        start = script.index('if "$osd"; then\n')
        end = script.index('    class_dir=', start)
        program = ('role=$1\nwork=/unused\ncheck() { echo "$1"; }\n' +
                   gating + script[start:end] + 'fi\n')
        for role in ("essential", "all", "client", "cephfs", "rbd-aux", "rgw", "mgr-modules"):
            result = subprocess.run(["sh", "-c", program, "probe", role],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            for tool in ("ceph-objectstore-tool", "ceph-kvstore-tool", "ceph-monstore-tool"):
                self.assertEqual("version:" + tool in result.stdout.split(),
                                 role in ("essential", "all"), (role, tool))

    def test_objectstore_version_requires_real_matching_output_without_a_store(self):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        definitions = script[script.index("check() {"):script.index("for utility in sh mkdir")]
        version = script[script.index("version() {"):script.index("# The Go kernel")]
        invocation = next(line for line in script.splitlines() if "check version:ceph-objectstore-tool " in line)
        program = 'work=$1\nfailed=0\n' + definitions + version + invocation + '\nexit $failed'
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "ceph-objectstore-tool"
            (Path(folder) / "awk").symlink_to(shutil.which("awk"))

            def run():
                return subprocess.run(["/bin/sh", "-c", program, "probe", folder],
                                      env=dict(os.environ, PATH=folder), capture_output=True,
                                      text=True, timeout=60)

            self.assertIn("FAILURE\tmissing_file\tversion:ceph-objectstore-tool", run().stdout)
            for body, failure in (
                    ("echo 'Must provide --data-path'; exit 1", "quick_failure"),
                    ("echo 'Usage: tool'", "quick_failure"),
                    ("echo 'error while loading shared libraries' >&2; exit 127", "loading_failure"),
                    ("echo 'ceph version 18.2.8 (abc) reef (stable)'", None)):
                binary.write_text('#!/bin/sh\n'
                                  'test "$#" = 5 && test "$1" = --data-path && test ! -e "$2" && '
                                  'test "$3 $4 $5" = "--op list --version" || exit 99\n' + body + '\n')
                binary.chmod(0o755)
                result = run()
                if failure:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("FAILURE\t" + failure + "\tversion:ceph-objectstore-tool", result.stdout)
                    self.assertNotIn("VERSION\t", result.stdout)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(role_check.parse_probe(result.stdout)[1][binary.name]["commit"], "abc")
                    with self.assertRaisesRegex(role_check.CheckError, "different release/commit"):
                        role_check.parse_probe(result.stdout + "VERSION\tceph-osd\tceph version 18.2.8 (def)\n")

    def test_monstore_version_requires_its_native_positional_arguments(self):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        functions = script[script.index('version() {'):script.index('# The Go kernel')]
        with tempfile.TemporaryDirectory() as temporary:
            binary = Path(temporary) / 'ceph-monstore-tool'
            binary.write_text('#!/bin/sh\n'
                              'test "$#" = 4 && test "$2" = get && test "$3" = monmap && '
                              'test "$4" = --version || exit 2\n'
                              'test ! -e "$1" || exit 3\n'
                              'echo "ceph version 20.2.4 (abc) tentacle (stable)"\n')
            binary.chmod(0o755)
            program = ('work=$1\nexternal_command() { test -x "$1"; }\n' + functions +
                       '\nversion "$2" "$work/nonexistent" get monmap\n')
            result = subprocess.run(['sh', '-c', program, 'probe', temporary, str(binary)],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('VERSION\t' + str(binary) + '\tceph version 20.2.4 (abc)', result.stdout)
            self.assertFalse((Path(temporary) / 'nonexistent').exists())
            binary.write_text('#!/bin/sh\nexit 127\n')
            result = subprocess.run(['sh', '-c', program, 'probe', temporary, str(binary)],
                                    capture_output=True, text=True, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('VERSION\t', result.stdout)


class KernelClientProbeTests(unittest.TestCase):
    symbols = ("setns", "mount", "umount2", "sethostname")

    def probe(self, role, missing="", usage="usage: rbd device map [options]", status=0):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        definitions = script[script.index("check() {"):script.index("for utility in sh mkdir")]
        gating = script[script.index("core=false\n"):script.index("# The Go kernel")]
        start = script.index('if "$client"; then\n    rbd_device_map_help()')
        block = script[start:script.index("\nfi\n", start) + 4]
        program = ("set -u\nrole=$1\nfailed=0\nwork=$2\n" + definitions + gating +
                   'if "$client" || "$cache"; then check version:rbd version rbd; fi\n' + block + "exit $failed\n")
        with tempfile.TemporaryDirectory() as temporary:
            rbd = Path(temporary) / "rbd"
            rbd.write_text("""#!/bin/sh
case "$*" in
    --version) echo "ceph version 20.2.4 (abc) tentacle (stable)" ;;
    "help device map") echo "no ceph.conf" >&2; echo "$USAGE"; exit "$STATUS" ;;
    *) exit 99 ;;
esac
""")
            rbd.chmod(0o755)
            python = Path(temporary) / "python3"
            python.write_text("""#!/bin/sh
exec "$PYTHON" -I -c '
import ctypes, os, sys, types
assert sys.argv[1:3] == ["-I", "-c"]
symbols = "setns mount umount2 sethostname".split()
libc = types.SimpleNamespace(**{s: object() for s in symbols if s != os.environ["MISSING"]})
ctypes.CDLL = lambda name, use_errno: libc if name is None and use_errno else None
sys.argv = sys.argv[3:]
exec(sys.argv[0])
' "$@"
""")
            python.chmod(0o755)
            env = dict(os.environ, PATH=temporary + os.pathsep + os.environ["PATH"], PYTHON=sys.executable,
                       USAGE=usage, STATUS=str(status), MISSING=missing)
            return subprocess.run(["/bin/sh", "-c", program, "probe", role, temporary],
                                  capture_output=True, text=True, env=env, timeout=30)

    def test_only_client_and_all_need_the_kernel_owner(self):
        for role in ("client", "all"):
            result = self.probe(role)
            self.assertEqual(result.returncode, 0, result.stderr)
            checks, _ = role_check.parse_probe(result.stdout)
            self.assertEqual({item["name"] for item in checks if item["status"] == "passed"},
                             {"version:rbd", "kernel-client:rbd-device-map"} |
                             {"library-load:kernel-client:" + name for name in self.symbols})
        for role in ("essential", "cephfs", "rbd-aux", "rgw", "mgr-modules"):
            result = self.probe(role, missing="setns", status=1)
            self.assertEqual(result.returncode, 0, (role, result.stderr))
            self.assertNotIn("kernel-client:", result.stdout)

    def assert_failure(self, result, name):
        self.assertEqual(result.returncode, 1, result.stderr)
        checks, versions = role_check.parse_probe(result.stdout)
        self.assertIn("rbd", versions)
        self.assertEqual([item["failure_stage"] for item in checks if item["status"] == "failed"],
                         ["quick:" + name])

    def test_each_missing_libc_symbol_is_identified(self):
        for symbol in self.symbols:
            with self.subTest(symbol=symbol):
                self.assert_failure(self.probe("client", missing=symbol), "library-load:kernel-client:" + symbol)

    def test_rbd_version_alone_cannot_establish_device_map_support(self):
        for options in ({"status": 1}, {"usage": "usage: rbd device unmap"}, {"usage": ""}):
            with self.subTest(options=options):
                self.assert_failure(self.probe("all", **options), "kernel-client:rbd-device-map")


class ImmutableCacheToolProbeTests(unittest.TestCase):
    """Runs the immutable cache tool checks of the quick check on this host's
    tools and on stubs that drop one form the Go library's lease uses."""

    FORMS = ("flock", "renameat2", "realpath", "stat", "find", "links", "rename", "text",
             "directories", "kill", "sleep", "mountinfo")

    @classmethod
    def setUpClass(cls):
        script = (role_check.HERE / "check-runtime.sh").read_text()
        definitions = script[script.index("check() {"):script.index("for utility in sh mkdir")]
        functions = script[script.index("cache_utilities="):script.index(
            'if "$core" || "$client" || "$cache" || "$fsmirror"')]
        start = script.index('    if "$cache"; then\n    for utility in $cache_utilities')
        block = script[start:script.index("\n    fi\n", start) + 8]
        gating = script[script.index("core=false\n"):script.index("version() {")]
        cls.program = ("set -u\nrole=$1\nfailed=0\nwork=$2\n" + definitions + gating + functions +
                       'if "$cache"; then\n' + block + "fi\nexit $failed\n")

    def run_checks(self, role="rbd-aux", stubs=None):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary) / "work"
            work.mkdir()
            bin_dir = Path(temporary) / "bin"
            bin_dir.mkdir()
            for name, body in (stubs or {}).items():
                stub = bin_dir / name
                stub.write_text("#!/bin/sh\n" + body)
                stub.chmod(0o755)
            environment = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"])
            result = subprocess.run(["/bin/sh", "-c", self.program, "sh", role, str(work)],
                                    env=environment, capture_output=True, text=True, timeout=120)
        checks = {}
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if fields[0] == "CHECK":
                checks[fields[2]] = fields[1]
        return result, checks

    def require_gnu_host(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("the forms are GNU coreutils/findutils/util-linux forms")
        for name in ("flock", "realpath", "find"):
            if shutil.which(name) is None:
                self.skipTest("the host has no " + name)

    def test_cache_roles_check_every_utility_and_form(self):
        for role in ("rbd-aux", "all"):
            with self.subTest(role):
                _, checks = self.run_checks(role)
                expected = {"immutable-cache:" + form for form in self.FORMS}
                expected |= {"path:" + name for name in ("flock", "realpath", "stat", "sha256sum", "find", "grep")}
                self.assertLessEqual(expected, set(checks))
        for role in ("essential", "client", "cephfs", "rgw"):
            with self.subTest(role):
                _, checks = self.run_checks(role)
                self.assertFalse([name for name in checks if name.startswith("immutable-cache:")])

    def test_host_gnu_tools_pass(self):
        self.require_gnu_host()
        result, checks = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual({name: state for name, state in checks.items() if state != "passed"}, {})

    def test_a_wrapped_sleep_passes(self):
        # coreutils-single runs sleep through a shebang wrapper of the
        # multi-call binary, so the child's command line is not "sleep 30".
        self.require_gnu_host()
        sleep = shutil.which("sleep")
        result, checks = self.run_checks(stubs={"sleep": 'exec %s "$@"\n' % sleep})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(checks.get("immutable-cache:flock"), "passed")
        self.assertEqual(checks.get("immutable-cache:kill"), "passed")

    def test_each_missing_or_wrong_form_fails(self):
        self.require_gnu_host()
        real = {name: shutil.which(name) for name in ("flock", "realpath", "stat", "find", "mv", "ln", "sha256sum")}
        cases = {
            "flock that never waits": ({"flock": "exit 0\n"}, "immutable-cache:flock"),
            "flock that ignores -E": ({"flock": 'test "$1" = -E && shift 2\nexec %s "$@"\n' % real["flock"]},
                                      "immutable-cache:flock"),
            "missing flock": ({"flock": "exit 127\n"}, "immutable-cache:flock"),
            "no renameat2 in libc": ({"python3": "exit 1\n"}, "immutable-cache:renameat2"),
            "realpath without -m": ({"realpath": 'test "$1" = -m && exit 1\nexec %s "$@"\n' % real["realpath"]},
                                    "immutable-cache:realpath"),
            "stat without birth": ({"stat": 'test "$2" = "%%d:%%i:%%w:%%f" && { echo 1:2; exit 0; }\nexec %s "$@"\n'
                                            % real["stat"]}, "immutable-cache:stat"),
            "wrong sha256sum": ({"sha256sum": "cat > /dev/null\necho '0  -'\n"}, "immutable-cache:stat"),
            "find without -printf": ({"find": 'for a; do test "$a" = -printf && exit 1; done\nexec %s "$@"\n'
                                              % real["find"]}, "immutable-cache:find"),
            "ln that replaces": ({"ln": 'test "$1" = -sT && exec %s -sfT "$2" "$3"\nexec %s "$@"\n'
                                        % (real["ln"], real["ln"])}, "immutable-cache:links"),
            "ln that ignores -T": ({"ln": 'case "$1" in -T) shift ;; -sT) shift; set -- -s "$@" ;; esac\n'
                                          'exec %s "$@"\n' % real["ln"]}, "immutable-cache:links"),
            "flock on writable files only": ({"flock": 'test -d /proc/self/fd/9 && exit 1\n'
                                                       'exec %s "$@"\n' % real["flock"]}, "immutable-cache:flock"),
            "mv that replaces": ({"mv": 'test "$1" = -nT && { rm -rf "$3"; exec %s -T "$2" "$3"; }\nexec %s "$@"\n'
                                        % (real["mv"], real["mv"])}, "immutable-cache:rename"),
            "integer-only sleep": ({"sleep": 'case "$1" in *.*) exit 1 ;; esac\nexec /bin/sleep "$@"\n'},
                                   "immutable-cache:sleep"),
        }
        for name, (stubs, failed) in cases.items():
            with self.subTest(name):
                result, checks = self.run_checks(stubs=stubs)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(checks.get(failed), "failed", result.stdout + result.stderr)

    def test_a_missing_utility_is_a_missing_file(self):
        self.require_gnu_host()
        with tempfile.TemporaryDirectory() as temporary:
            shadow = Path(temporary)
            for directory in os.environ["PATH"].split(os.pathsep):
                for entry in Path(directory).glob("*") if Path(directory).is_dir() else ():
                    target = shadow / entry.name
                    if entry.name != "sha256sum" and not target.exists() and os.access(entry, os.X_OK):
                        target.symlink_to(entry)
            script = self.program
            result = subprocess.run(["/bin/sh", "-c", script, "sh", "rbd-aux", temporary + "/work"],
                                    env=dict(os.environ, PATH=str(shadow)), capture_output=True, text=True,
                                    timeout=120, cwd=temporary)
        self.assertIn("FAILURE\tmissing_file\tpath:sha256sum", result.stdout, result.stdout + result.stderr)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
