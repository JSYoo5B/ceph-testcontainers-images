"""The Docker build of each source image, without an engine or registry."""
from pathlib import Path
import re
import subprocess
import unittest

from catalog import releases
from distros import source


def words(command, option):
    return [command[i + 1] for i, word in enumerate(command) if word == option]


class SourceBuildTests(unittest.TestCase):
    def test_a_build_loads_one_local_image_and_uses_no_registry(self):
        for base, available in releases.BASES.items():
            with self.subTest(base=base):
                calls = []
                release = list(available)[0]
                name = source.build(base, release, "linux/amd64", execute=lambda command, check: calls.append((command, check)))
                self.assertEqual(name, "ceph-source:" + base.replace("-", "") + "-" + release)
                (command, check), = calls
                self.assertTrue(check)
                self.assertIn("--load", command)
                self.assertFalse([word for word in command if word == "--push" or word.startswith("--cache-")])
                self.assertEqual((words(command, "-t"), words(command, "--platform")), ([name], ["linux/amd64"]))
                self.assertEqual(words(command, "--file"), [str(source.HERE / base / "Dockerfile")])
                self.assertEqual(command[-1], str(source.HERE))

    def test_the_ceph_version_and_the_platform_are_the_only_inputs(self):
        for base, available in releases.BASES.items():
            for release in available:
                with self.subTest(base=base, release=release):
                    command = source.command(base, release, "linux/amd64", "name")
                    self.assertEqual(words(command, "--build-arg"), ["CEPH_RELEASE=" + release])
            dockerfile = Path(words(command, "--file")[0]).read_text()
            self.assertEqual(set(re.findall(r"^ARG (.+)$", dockerfile, re.M)), {"CEPH_RELEASE"})
            # The base is pinned, and no Ceph patch version is named.
            for image in re.findall(r"^FROM (\S+:\S+)", dockerfile, re.M):
                self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")
            self.assertEqual(re.findall(r"\b\d\d\.2\.\d+", dockerfile), [])

    def test_an_unavailable_combination_is_refused_with_the_choices(self):
        for base, release, platform, choice in (
                ("ubuntu-26.04", "20.2.6", "linux/amd64", "ubuntu-24.04"), ("official", "20.2.6", "linux/amd64", "already is"),
                ("ubuntu-24.04", "20.2.3", "linux/amd64", "20.2.6"), ("alpine-3.23", "19.2.4", "linux/amd64", "19.2.3"),
                ("debian-12", "1.2.3", "linux/amd64", "19.2.5"),
                ("debian-12", "18.2.8", "linux/arm64", "linux/amd64")):
            with self.subTest(base=base, release=release), self.assertRaisesRegex(ValueError, choice):
                source.build(base, release, platform, execute=lambda *_, **__: self.fail("nothing may be built"))

    def test_a_failed_build_is_reported(self):
        def fail(command, check):
            raise subprocess.CalledProcessError(1, command)
        with self.assertRaises(subprocess.CalledProcessError):
            source.build("debian-12", releases.DEFAULT, "linux/amd64", execute=fail)


if __name__ == "__main__":
    unittest.main()
