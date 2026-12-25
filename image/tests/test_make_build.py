"""Exercise Make's real build commands without an engine or registry."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]



class MakeBuildTests(unittest.TestCase):
    def run_make(self, target, platform="linux/amd64", fail_role="", release="20.2.4", role_check=None):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            python = directory / "python3"
            import sys
            python.write_text("#!"+sys.executable+"\nimport json,os,sys\nif len(sys.argv)>1 and sys.argv[1].endswith('image/roles/build.py'):\n"
                              "    open(os.environ['ROLE_BUILDS'],'a').write(json.dumps(sys.argv[2:])+'\\n'); sys.exit(0)\n"
                              "os.execv(sys.executable,[sys.executable,*sys.argv[1:]])\n")
            python.chmod(0o755)
            docker = directory / "docker"
            docker.write_text('''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['BUILD_COMMANDS'], 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
if '--target' in sys.argv and sys.argv[sys.argv.index('--target') + 1] == os.environ['FAIL_ROLE']:
    sys.exit(42)
''')
            docker.chmod(0o755)
            log = directory / "commands.jsonl"
            builds = directory / "role-builds.jsonl"
            env = dict(os.environ, PATH=str(directory) + os.pathsep + os.environ["PATH"],
                       BUILD_COMMANDS=str(log), ROLE_BUILDS=str(builds), FAIL_ROLE=fail_role)
            result = subprocess.run([
                "make", "--no-print-directory", "-s", target,
                *([] if role_check is None else ["ROLE_CHECK=" + role_check]),
                "CEPH_RELEASE=" + release, "PLATFORM=" + platform, "IMAGE_REPOSITORY=build-test",
            ], cwd=ROOT, env=env, text=True, capture_output=True)
            commands = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            self.role_builds = [json.loads(line) for line in builds.read_text().splitlines()] if builds.exists() else []
            return result, commands

    def test_ci_owns_the_single_quick_report(self):
        for level in (None, "none"):
            result, _ = self.run_make("role-images", role_check=level)
            self.assertEqual(result.returncode, 0, result.stderr)
            command, = self.role_builds
            if level is None:
                self.assertEqual(command[command.index("--check") + 1], "quick")
            else:
                self.assertNotIn("--check", command)

    def test_a_build_loads_one_local_image_and_uses_no_registry(self):
        for target in ("debian-images", "ubuntu-images", "netem-image"):
            with self.subTest(target=target):
                result, commands = self.run_make(target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(commands), 1)
                for command in commands:
                    self.assertFalse([arg for arg in command if arg.startswith("--cache-")])
                    self.assertIn("--load", command)
                    self.assertNotIn("--push", command)

    def test_catalogued_build_arguments_reach_docker_as_whole_words(self):
        for distribution in ("debian", "ubuntu"):
            with self.subTest(distribution=distribution):
                result, commands = self.run_make(distribution + "-images", release="21.2.0")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(commands), 1)
                version = "21.2.0-1" + {"debian": "bookworm", "ubuntu": "noble"}[distribution]
                self.assertIn("CEPH_MGR_PACKAGES=ceph-mgr-mirroring=%s ceph-mgr-snap-schedule=%s"
                              % (version, version), commands[0])
                self.assertIn("CEPH_PACKAGE_VERSION=" + version, commands[0])

    def test_official_roles_extract_the_pinned_native_child(self):
        import sys
        sys.path.insert(0, str(ROOT / "image"))
        import releases
        for release, architecture, restored in (("21.2.0", "arm64", False), ("19.2.0", "amd64", True),
                                                ("18.2.0", "amd64", True), ("18.2.7", "arm64", True),
                                                ("18.2.8", "arm64", False)):
            with self.subTest(release=release, architecture=architecture):
                result, commands = self.run_make("role-images", platform="linux/" + architecture, release=release)
                self.assertEqual(result.returncode, 0, result.stderr)
                child = releases.official(release, architecture)
                self.assertEqual(commands, [["pull", "--platform", "linux/" + architecture, child]])
                self.assertEqual(len(self.role_builds), 1)
                build = self.role_builds[0]
                self.assertEqual(build[build.index("--source-image") + 1], child)
                self.assertEqual(build[build.index("--tag") + 1], "official-" + release)
                self.assertEqual("--restore-ceph-license" in build, restored)
                if restored:
                    self.assertEqual(build[build.index("--restore-ceph-license") + 1], release)

    def test_reef_workarounds_use_only_the_affected_inputs(self):
        for patch in (0, 1, 2, 4, 5, 6, 7, 8):
            release = f"18.2.{patch}"
            for arch in ("amd64", "arm64"):
                with self.subTest(release=release, arch=arch):
                    result, _ = self.run_make("role-images", release=release, platform="linux/" + arch)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    build, = self.role_builds
                    unwind = arch == "arm64" and patch >= 4
                    self.assertEqual("--runtime-env" in build, unwind)
                    if unwind:
                        self.assertEqual(build[build.index("--runtime-env") + 1],
                                         "TCMALLOC_STACKTRACE_METHOD=generic_fp")
        for variant, release in (("ubuntu", "18.2.0"), ("ubuntu", "18.2.1"), ("debian", "18.2.2")):
            with self.subTest(variant=variant, release=release):
                result, commands = self.run_make(variant + "-images", release=release)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("CEPH_MGR_PACKAGES=python3-distutils python3-bcrypt", commands[0])
                build, = self.role_builds
                self.assertNotIn("--runtime-env", build)
                self.assertEqual("--restore-ceph-license" in build, release == "18.2.0")
                if release == "18.2.0":
                    self.assertEqual(build[build.index("--restore-ceph-license") + 1], release)

    def test_a_failed_source_build_fails_the_target(self):
        result, commands = self.run_make("debian-images", fail_role="all")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual([command[command.index("--target") + 1] for command in commands], ["all"])


if __name__ == "__main__":
    unittest.main()
