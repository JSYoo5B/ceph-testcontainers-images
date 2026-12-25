"""The commands in bin/: their help, the values they refuse and what they run."""
import contextlib
import importlib.machinery
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

from check import extension_check, extension_test, role_check
from distros import own_build, own_files, own_packages, source
from extensions import build
from roles import extract

BIN = Path(__file__).resolve().parents[2] / "bin"
COMMANDS = sorted(path for path in BIN.iterdir() if path.is_file() and path.suffix != ".md")


class CommandTests(unittest.TestCase):
    def run_command(self, name, *arguments):
        """Run a command in process, so that its actions can be replaced."""
        loader = importlib.machinery.SourceFileLoader("command_" + name.replace("-", "_"), str(BIN / name))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        written = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = written
        with mock.patch.object(sys, "argv", [name, *arguments]), contextlib.redirect_stdout(io.StringIO()):
            return module.main()

    def test_every_command_has_its_own_help(self):
        self.assertEqual(len(COMMANDS), 11)
        for path in COMMANDS:
            with self.subTest(command=path.name):
                result = subprocess.run([str(path), "--help"], capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertIn("bin/" + path.name, result.stdout)

    def test_unknown_values_are_refused_with_the_valid_choices(self):
        for command, choice in ((("build-source", "ubuntu-26.04", "20.2.6"), "ubuntu-24.04"),
                                (("build-source", "ubuntu-24.04", "20.2.3"), "20.2.6"),
                                (("build-source", "debian-12", "18.2.8", "--platform", "linux/arm64"), "linux/amd64"),
                                (("build-extension", "nothing"), "netem"), (("check-extension", "nothing", "image"), "netem"),
                                (("check-role", "nothing", "image"), "essential"), (("test-roles", "nothing", "image"), "rgw-s3"),
                                (("test-extension", "blockio", "x", "image"), "netem"),
                                (("test-extension", "netem", "jitter", "image"), "packet-faults"),
                                (("test-extension", "clock", "load", "image", "--release", "18.2.0"), "18.2.4"),
                                (("build-source-from-packages", "alpine-3.24", "."), "debian-12"),
                                (("build-source-from-files", "image", "/nonexistent"), "not a directory"),
                                (("build-source-from-build", "image", "/nonexistent"), "CMakeCache.txt"),
                                (("extract-roles", "image", "--role", "osd"), "essential"),
                                (("extract-roles", "image", "--platform", "linux/s390x"), "linux/arm64")):
            with self.subTest(command=command):
                result = subprocess.run([str(BIN / command[0]), *command[1:]], capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(choice, result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_builds_receive_the_named_input(self):
        with mock.patch.object(source, "build", return_value="tag") as run:
            self.run_command("build-source", "debian-12", "20.2.6", "--platform", "linux/arm64", "--output-name", "mine:tag")
        run.assert_called_once_with("debian-12", "20.2.6", "linux/arm64", "mine:tag")
        with mock.patch.object(build, "build", return_value="tag") as run:
            self.run_command("build-extension", "netem", "--platform", "linux/arm64")
        run.assert_called_once_with("netem", "linux/arm64", None)
        with mock.patch.object(extract, "extract") as run:
            self.run_command("extract-roles", "mine:source", "--output-name", "mine:tag", "--output-dir", "out")
        run.assert_called_once_with("mine:source", None, "mine:tag", Path("out"), None)
        with mock.patch.object(extract, "extract") as run:
            self.run_command("extract-roles", "mine:source", "--role", "rgw")
        run.assert_called_once_with("mine:source", None, None, None, "rgw")

    def test_own_inputs_reach_the_code_that_builds_them(self):
        record = {"files": [], "left_out": [], "packages": [], "packages_removed": []}
        options = ("--assign", "rgw=/a", "--leave-out", "/b", "--keep-debug", "--output-name", "mine:tag")
        for module, command, expected in (
                (own_packages, ("build-source-from-packages", "debian-12", "debs", "--platform", "linux/arm64"),
                 mock.call("debian-12", Path("debs"), "linux/arm64", None)),
                (own_files, ("build-source-from-files", "image", "tree", *options),
                 mock.call("image", Path("tree"), None, "mine:tag", ["rgw=/a"], ["/b"], True)),
                (own_build, ("build-source-from-build", "image", "build", "--target", "ceph-osd", "--build-image", "env", *options),
                 mock.call("image", Path("build"), ["ceph-osd"], "env", "mine:tag", ["rgw=/a"], ["/b"], True))):
            with self.subTest(command=command[0]), \
                    mock.patch.object(module, "build", return_value=("tag", record, Path("report.json"))) as run:
                self.run_command(*command)
                self.assertEqual(run.call_args, expected)

    def test_checks_return_the_result_of_the_checker(self):
        for code in (0, 1):
            for module, function, command, expected in (
                    (role_check, "check", ("check-role", "mgr-modules", "image", "--mgr-module", "volumes"),
                     mock.call("mgr-modules", "image", "linux/arm64", ["volumes"], None)),
                    (role_check, "test", ("test-roles", "rbd", "whole", "client=mine"),
                     mock.call("rbd", ["all=whole", "client=mine"], "linux/arm64", None)),
                    (extension_check, "check", ("check-extension", "netem", "image"),
                     mock.call("netem", "image", "linux/arm64", output=None)),
                    (extension_test, "run", ("test-extension", "netem", "rate", "image", "--release", "19.2.5"),
                     mock.call("netem", "rate", "image", "linux/arm64", "19.2.5", None))):
                with self.subTest(command=command), mock.patch.object(module, function, return_value=code) as run:
                    self.assertEqual(self.run_command(*command, "--platform", "linux/arm64"), code)
                    self.assertEqual(run.call_args, expected)


if __name__ == "__main__":
    unittest.main()
