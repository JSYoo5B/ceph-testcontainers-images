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
from distros import source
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
        self.assertEqual(len(COMMANDS), 8)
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
        run.assert_called_once_with("mine:source", None, "mine:tag", Path("out"))

    def test_checks_return_the_result_of_the_checker(self):
        for code in (0, 1):
            with mock.patch.object(role_check, "main", return_value=code) as run:
                self.assertEqual(self.run_command("check-role", "mgr-modules", "image", "--mgr-module", "volumes"), code)
            run.assert_called_once_with(["--image", "mgr-modules=image", "--mgr-module", "volumes"])
            with mock.patch.object(role_check, "main", return_value=code) as run:
                self.assertEqual(self.run_command("test-roles", "rbd", "whole", "client=mine", "--platform", "linux/arm64"), code)
            run.assert_called_once_with(["--full", "--scenario", "rbd", "--image", "all=whole", "--image", "client=mine",
                                         "--platform", "linux/arm64"])
            for command, expected in (
                    (("check-extension", "netem", "image"), ("netem", extension_test.CHECK, "image", "linux/arm64")),
                    (("test-extension", "netem", "rate", "image", "--release", "19.2.5"),
                     ("netem", "rate", "image", "linux/arm64", "19.2.5", None))):
                with mock.patch.object(extension_test, "run", return_value=code) as run:
                    self.assertEqual(self.run_command(*command, "--platform", "linux/arm64"), code)
                self.assertEqual(run.call_args.args, expected)
        self.assertEqual(set(extension_test.TESTS) - set(extension_check.EXTENSIONS), set())


if __name__ == "__main__":
    unittest.main()
