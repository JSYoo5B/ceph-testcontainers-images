"""The Docker build of each source image, without an engine or registry."""
import subprocess
import unittest

from catalog import releases
from distros import source


def words(command, option):
    return [command[i + 1] for i, word in enumerate(command) if word == option]


class SourceBuildTests(unittest.TestCase):
    def test_a_build_loads_one_local_image_and_uses_no_registry(self):
        for base, available in releases.prepared().items():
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
                self.assertTrue(command[-1].endswith("distros/" + base))

    def test_catalogued_build_arguments_reach_docker_as_whole_words(self):
        for base, suite in (("debian-12", "bookworm"), ("ubuntu-24.04", "noble")):
            with self.subTest(base=base):
                values = words(source.command(base, "21.2.0", "linux/amd64", "name"), "--build-arg")
                version = "21.2.0-1" + suite
                self.assertIn("CEPH_MGR_PACKAGES=ceph-mgr-mirroring=%s ceph-mgr-snap-schedule=%s" % (version, version), values)
                self.assertIn("CEPH_PACKAGE_VERSION=" + version, values)
        for base, release in (("ubuntu-22.04", "18.2.0"), ("debian-12", "18.2.2")):
            self.assertIn("CEPH_MGR_PACKAGES=python3-distutils python3-bcrypt",
                          words(source.command(base, release, "linux/amd64", "name"), "--build-arg"))

    def test_an_unavailable_combination_is_refused_with_the_choices(self):
        for base, release, platform, choice in (
                ("ubuntu-26.04", "20.2.6", "linux/amd64", "ubuntu-24.04"), ("official", "20.2.6", "linux/amd64", "already is"),
                ("ubuntu-24.04", "20.2.3", "linux/amd64", "20.2.6"), ("debian-12", "1.2.3", "linux/amd64", "19.2.5"),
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
