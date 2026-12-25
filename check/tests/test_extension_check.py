import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

from check import role_check
from check import extension_check
from check import extension_runtime
from check.tests.test_extension_netem import FakeEngine, HELPER


class ExtensionCheckTests(unittest.TestCase):
    def setUp(self):
        self.output = Path(tempfile.mkdtemp())

    def engine(self, **kwargs):
        engine = FakeEngine(**kwargs)
        patch = mock.patch.object(extension_runtime, "docker", engine)
        patch.start()
        self.addCleanup(patch.stop)
        return engine

    def test_quick_cleanup_failure_is_not_an_image_failure(self):
        image = dict(HELPER, labels={})

        def probe(extension, checked, output):
            checked.update(status="passed", checks=[], cleanup={"status": "failed", "errors": ["timed out"]})

        with mock.patch.object(role_check, "inspect_image", return_value=dict(image)), \
                mock.patch.object(extension_runtime, "docker", return_value=(0, json.dumps([{"Config": {"Labels": {}}}]))), \
                mock.patch.object(extension_check, "probe", side_effect=probe), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            self.assertEqual(extension_check.check("netem", "x", output=self.output / "quick"), 1)
        report = json.loads((self.output / "quick" / "extension-report.json").read_text())
        self.assertEqual(report["failure_kind"], "checker_failure")

    def test_cleanup_survives_timeouts_and_failed_inventories(self):
        engine = self.engine()
        engine.containers["c1"] = {"labels": {"l"}, "namespace": 1, "network": "n", "net_admin": False}
        engine.networks["n1"] = {"l"}
        original = engine.handle
        calls = []

        def flaky(command):
            calls.append(command[0])
            if command[0] == "rm" and calls.count("rm") == 1:
                raise extension_runtime.CheckError("Docker command timed out", "timeout")
            return original(command)

        with mock.patch.object(extension_runtime, "docker", lambda *c, timeout=120, check_exit=True: flaky(list(c))):
            result = extension_runtime.cleanup("l", self.output)
        # The network was still removed, and the container stayed as a leftover.
        self.assertEqual(engine.networks, {})
        self.assertEqual((result["status"], result["leftovers"]), ("failed", ["c1"]))
        self.assertIn("timed out", result["errors"][0])

        def blind(command):
            if command[0] in ("ps", "network") and "ls" in command or command[0] == "ps":
                return 1, ""
            return original(command)

        with mock.patch.object(extension_runtime, "docker", lambda *c, timeout=120, check_exit=True: blind(list(c))):
            result = extension_runtime.cleanup("l", self.output)
        self.assertEqual((result["status"], result["leftovers"]), ("failed", []))

    def test_probe_output_keeps_failures_and_versions(self):
        rows = ["CHECK\t%s\t%s\n" % ("failed" if name == "path:tc" else "passed", name)
                for name in extension_check.QUICK_CHECKS["netem"]]
        output = ("".join(rows) + "FAILURE\tmissing_executable\tpath:tc\n"
                  "VERSION\tip\tip utility, iproute2-6.1.0\nCOMPLETE\tnetem\n")
        checks, versions, complete = extension_check.parse_probe(output, "netem")
        self.assertTrue(complete)
        self.assertEqual(versions, {"ip": "ip utility, iproute2-6.1.0"})
        failed = next(item for item in checks if item["name"] == "path:tc")
        self.assertEqual(failed["failure_kind"], "missing_executable")
        self.assertFalse(extension_check.parse_probe("CHECK\tpassed\tpath:sh\n", "netem")[2])
        with self.assertRaises(extension_runtime.CheckError):
            extension_check.parse_probe("garbage\n", "netem")

    def test_a_probe_that_skips_or_repeats_a_contract_check_is_incomplete(self):
        for extension, names in extension_check.QUICK_CHECKS.items():
            complete = "".join("CHECK\tpassed\t%s\n" % name for name in names)
            done = "COMPLETE\t" + extension + "\n"
            self.assertTrue(extension_check.parse_probe(complete + done, extension)[2], extension)
            for dropped in names:
                output = "".join("CHECK\tpassed\t%s\n" % name for name in names if name != dropped) + done
                with self.subTest(extension=extension, dropped=dropped):
                    self.assertFalse(extension_check.parse_probe(output, extension)[2])
                    self.assertEqual(extension_check.probe_gaps(extension_check.parse_probe(output, extension)[0],
                                                                extension), [dropped])
            with self.subTest(extension=extension, repeated=names[0]):
                repeated = complete + "CHECK\tpassed\t%s\n" % names[0] + done
                self.assertFalse(extension_check.parse_probe(repeated, extension)[2])

    def test_each_probe_reports_exactly_its_contract_checks(self):
        # The probe scripts and QUICK_CHECKS must name the same checks, so that
        # a probe edit that drops a check also has to change the contract list.
        # The clock helper runs no probe; test_extension_clock.py ties its
        # checks to QUICK_CHECKS.
        for extension, spec in extension_check.EXTENSIONS.items():
            if extension == "clock":
                continue
            script = Path(spec["probe"]).read_text()
            loops = re.findall(r'^for utility in ([^;]+); do\n\s+check "path:\$utility"', script, re.M)
            names = ["path:" + utility for loop in loops for utility in loop.split()]
            direct = re.findall(r"^check (\S+) ", script, re.M)
            names += direct
            with self.subTest(extension=extension):
                self.assertEqual(names, list(extension_check.QUICK_CHECKS[extension]))
                # No check call hides from the extraction above.
                self.assertEqual(len(re.findall(r"^\s*check ", script, re.M)), len(loops) + len(direct))

    def test_a_failed_requirement_is_printed_with_what_is_missing(self):
        output = "".join("CHECK\tpassed\t%s\n" % name for name in extension_check.QUICK_CHECKS["insmoder"]
                         if name not in ("path:modinfo", "python-runtime"))
        output += ("CHECK\tfailed\tpath:modinfo\nFAILURE\tmissing_executable\tpath:modinfo\n"
                   "Traceback (most recent call last):\n  raise error\nModuleNotFoundError: No module named 'json'\n"
                   "CHECK\tfailed\tpython-runtime\nFAILURE\tloading_failure\tpython-runtime\nCOMPLETE\tinsmoder\n")
        self.engine()
        printed = io.StringIO()
        with mock.patch.object(role_check, "inspect_image", return_value=dict(HELPER)), \
                mock.patch.object(extension_runtime, "docker", return_value=(0, json.dumps([{"Config": {}}]))), \
                mock.patch.object(extension_runtime, "remove_container", return_value={"status": "passed", "errors": []}), \
                mock.patch.object(extension_check.subprocess, "run",
                                  return_value=mock.Mock(returncode=1, stdout=output, stderr="")), \
                contextlib.redirect_stdout(printed):
            self.assertEqual(extension_check.check("insmoder", "mine", output=self.output / "lines"), 1)
        lines = printed.getvalue().splitlines()
        self.assertIn("PASS  path:insmod", lines)
        self.assertIn("FAIL  path:modinfo: command modinfo is missing", lines)
        self.assertIn("FAIL  python-runtime: loading failure (ModuleNotFoundError: No module named 'json')", lines)
        self.assertEqual(lines[-1], "FAILED: insmoder mine: The image does not meet the insmoder contract")

    def test_a_start_failure_names_the_missing_shell_or_the_engine_error(self):
        for number, (error, message, kind) in enumerate((
                ('exec: "sh": executable file not found in $PATH', "command sh is missing", "image_unsupported"),
                ("no space left on device", "The probe did not start (exit 1)", "checker_failure"))):
            printed = io.StringIO()
            output = self.output / ("start-%d" % number)
            with self.subTest(error=error), \
                    mock.patch.object(role_check, "inspect_image", return_value=dict(HELPER)), \
                    mock.patch.object(extension_runtime, "docker", return_value=(0, json.dumps([{"Config": {}}]))), \
                    mock.patch.object(extension_runtime, "remove_container",
                                      return_value={"status": "passed", "errors": []}), \
                    mock.patch.object(extension_check.subprocess, "run", return_value=mock.Mock(
                        returncode=1, stdout="", stderr="Error response from daemon: " + error + "\n")), \
                    contextlib.redirect_stdout(printed):
                self.assertEqual(extension_check.check("netem", "mine", output=output), 1)
                verdict = printed.getvalue().splitlines()[-1]
                self.assertTrue(verdict.startswith("FAILED: netem mine: " + message), verdict)
                self.assertIn(error, verdict)
                self.assertEqual(json.loads((output / "extension-report.json").read_text())["failure_kind"], kind)

    def test_a_missing_option_is_named_and_is_not_a_loader_error(self):
        # Runs check() and cli_help() of both probes against a substitute tool.
        for extension, name, options in (
                ("blockio", "losetup", "--find --show --detach --associated --list --json --output"),
                ("insmoder", "insmoder", "check load status verify-restart retire --confirm-engine-kernel")):
            script = extension_check.EXTENSIONS[extension]["probe"].read_text()
            functions = "".join(re.search(r"^" + function + r"\(\) \{.*?\n\}\n", script, re.S | re.M).group()
                                for function in ("check", "cli_help"))
            command = re.search(r"^check cli:" + name + " .*$", script, re.M).group()
            self.assertTrue(command.endswith(options))
            offered, _, absent = options.rpartition(" ")
            loader = "libmissing.so.1: cannot open shared object file"
            for text, code, line in (
                    (options, 0, "PASS  cli:" + name),
                    (offered, 0, "FAIL  cli:%s: unsupported feature (help lacks %s)" % (name, absent)),
                    (loader, 127, "FAIL  cli:%s: loading failure (%s)" % (name, loader))):
                tool = "%s() { printf '%%s\\n' '%s'; return %d; }\n" % (name, text, code)
                with self.subTest(extension=extension, line=line):
                    result = role_check.subprocess.run(["sh", "-c", functions + tool + command],
                                                       capture_output=True, text=True, timeout=10)
                    checks, _ = role_check.parse_checks(result.stdout)
                    self.assertEqual([role_check.result_line(item) for item in checks], [line])


if __name__ == "__main__":
    unittest.main()
