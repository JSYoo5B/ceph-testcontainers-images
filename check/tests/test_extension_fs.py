"""The refusals of fs-format, which need no filesystem tool. Everything that
writes runs in the image (extensions/fs/check-fs.sh)."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from check import extension_check

HELPER = extension_check.HELPERS / "fs"
MODES = ("normal", "fail-before", "fail-after", "stall")


def fs_format(*arguments):
    return subprocess.run(["sh", str(HELPER / "fs-format.sh"), *arguments], capture_output=True, text=True, timeout=10)


class FsFormatTests(unittest.TestCase):
    def test_refuses_a_bad_request_and_leaves_the_target_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.write_bytes(b"data")
            for arguments, reason in (
                    (("--mode", "fail-sometimes", "ext4", str(target)), "unknown mode 'fail-sometimes'"),
                    (("--mode=", "ext4", str(target)), "unknown mode ''"),
                    (("--mode",), "--mode needs a value"),
                    (("ext4",), "name a filesystem type and a target"),
                    (("zfs", str(target)), "unknown filesystem type 'zfs'"),
                    (("ext4", "target"), "is not an absolute path"),
                    (("ext4", directory), "is not an existing block device or regular file"),
                    (("ext4", str(target) + "-missing"), "is not an existing block device or regular file")):
                with self.subTest(arguments=arguments):
                    result = fs_format(*arguments)
                    self.assertEqual((result.returncode, result.stdout), (64, ""))
                    self.assertIn(reason, result.stderr)
                    self.assertEqual(target.read_bytes(), b"data")

    def test_help_lists_every_mode(self):
        result = fs_format("--help")
        self.assertEqual(result.returncode, 0)
        for mode in MODES:
            self.assertRegex(result.stdout, r"(?m)^(MODE)? +" + mode + " ")

    def test_the_probe_runs_every_mode_on_every_filesystem(self):
        for mode in MODES:
            for kind in ("ext4", "xfs", "btrfs"):
                self.assertIn("mode:" + mode + "-" + kind, extension_check.QUICK_CHECKS["fs"])

    def test_scripts_are_valid_shell(self):
        for path in HELPER.glob("*.sh"):
            with self.subTest(path=path.name):
                self.assertEqual(subprocess.run(["sh", "-n", str(path)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
