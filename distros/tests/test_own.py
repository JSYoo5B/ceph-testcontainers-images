"""The source images of a user's own Ceph, without an engine."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from distros import own, own_build, own_files, own_packages


def script(name):
    """A module that runs inside an image, where it is a plain script."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), own.HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


place, packages = script("own-place"), script("own-packages")
VERSION = "ceph version 20.2.6-12-gabc (93037348) tentacle (stable)"


class Engine:
    """Stands for docker: the report pass writes a record."""

    def __init__(self, **record):
        self.record, self.commands = {"ceph_version": VERSION, "files": [], "left_out": [], **record}, []

    def __call__(self, command, check):
        self.commands.append(command)
        for word in command:
            if word.startswith("type=local,dest="):
                (Path(word.split("dest=")[1]) / "supplied.json").write_text(json.dumps(self.record))


class OwnTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        patch = mock.patch.object(own, "PROJECT", self.root / "project")
        patch.start()
        self.addCleanup(patch.stop)

    def file(self, path, content=""):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return target


class BuildTests(OwnTests):
    def test_a_build_reports_first_and_then_loads_one_local_image(self):
        self.file("debs/ceph.deb")
        engine = Engine()
        name, record, report = own_packages.build("debian-12", self.root / "debs", "linux/amd64", execute=engine)
        self.assertEqual(name, "ceph-source:debian12-20.2.6-12-gabc-own")
        self.assertEqual(json.loads(report.read_text()), record)
        first, second = engine.commands
        self.assertNotIn("--load", first)
        self.assertEqual(second[second.index("--load") + 1:][:2], ["-t", name])
        for command in engine.commands:
            self.assertFalse([word for word in command if "push" in word or "type=registry" in word])

    def test_packages_need_a_base_of_their_format(self):
        self.file("debs/ceph.deb")
        self.file("rpms/ceph.rpm")
        for base, directory, reason in (("alpine-3.24", "debs", "debian-12"), ("debian-13", "debs", "debian-12"),
                                        ("debian-12", "rpms", "no .deb"), ("quay.io/ceph/ceph:v20", "debs", "no .rpm"),
                                        ("mine:deb", "rpms", "not an official")):
            with self.subTest(base=base), self.assertRaisesRegex(own.Refused, reason):
                own_packages.build(base, self.root / directory, "linux/amd64", execute=self.fail,
                                   describe=lambda *_: {"backend": "deb"})

    def test_a_refused_tree_builds_no_image_and_names_every_reason(self):
        self.file("tree/usr/bin/new")
        engine = Engine(problems=["Missing shared library libx.so.1, needed by /usr/bin/new"], unassigned=["/usr/bin/new"])
        with self.assertRaises(own.Refused) as refused:
            own_files.build("image", self.root / "tree", "linux/amd64", execute=engine, facts={"backend": "deb", "base": "x"})
        for part in ("libx.so.1", "  /usr/bin/new", "--assign", "--leave-out", "Report: "):
            self.assertIn(part, str(refused.exception))
        self.assertEqual(len(engine.commands), 1)

    def test_a_failed_build_points_to_its_output(self):
        def fail(command, check):
            raise subprocess.CalledProcessError(1, command)
        self.file("debs/ceph.deb")
        with self.assertRaisesRegex(own.Refused, "build output"):
            own_packages.build("debian-12", self.root / "debs", "linux/amd64", execute=fail)

    def test_many_paths_are_counted_by_directory(self):
        self.assertEqual(own.listed(["/a/%d" % n for n in range(50)] + ["/b/c"]), ["  /a/ (50)", "  /b/ (1)"])
        deep = ["/usr/share/%d/x/file" % n for n in range(50)] + ["/usr/bin/tool"]
        self.assertEqual(own.listed(deep), ["  /usr/bin/ (1)", "  /usr/share/ (50)"])

    def test_assignments_name_known_roles_and_absolute_paths(self):
        self.assertEqual(own_files.assignments(["client,rgw=/a", "cephfs=/a"], "deb"), {"/a": ["cephfs", "client", "rgw"]})
        self.assertEqual(own_files.assignments(["mgr-modules=/a"], "rpm"), {"/a": ["mgr-modules"]})
        for value in ("osd=/a", "mgr-modules=/a", "client", "client=a"):
            with self.subTest(value=value), self.assertRaises(own.Refused):
                own_files.assignments([value], "deb")


class PlaceTests(unittest.TestCase):
    def select(self, paths, owned=(), known=None, assign=None, leave_out=()):
        entries, left_out, unassigned, unused = place.select(
            {path: path for path in paths}, set(owned), known or {}, {"assign": assign or {}, "leave_out": leave_out})
        return {entry["path"]: entry.get("roles", entry["status"]) for entry, _ in entries}, left_out, unassigned, unused

    def test_a_new_file_needs_a_role_and_a_packaged_one_keeps_its_place(self):
        self.assertEqual(self.select(["/x/osd", "/x/new"], ["/x/osd"]), ({"/x/osd": "replaced"}, [], ["/x/new"], []))
        self.assertEqual(self.select(["/x/new"], known={"/x/new": ["rgw"]}), ({"/x/new": ["rgw"]}, [], [], []))

    def test_the_most_specific_path_decides(self):
        chosen = self.select(["/x/a/1", "/x/a/2", "/x/lib.so"], assign={"/x/a": ["client"], "/x/*.so": ["rgw"]},
                             leave_out=["/x/a/2", "/y"])
        self.assertEqual(chosen, ({"/x/a/1": ["client"], "/x/lib.so": ["rgw"]}, ["/x/a/2"], [], ["/y"]))

    def test_bytecode_is_ignored(self):
        self.assertEqual(self.select(["/x/__pycache__/m.pyc", "/x/m.pyc"]), ({}, [], [], []))

    def test_ldd_output_names_missing_libraries_and_versions(self):
        output = ("/usr/bin/x: /lib/libc.so.6: version `GLIBC_2.38' not found (required by /usr/bin/x)\n"
                  "\tlibfoo.so.1 => not found\n\tlibc.so.6 => /lib/libc.so.6 (0x1)\n"
                  "Error loading shared library libbar.so.2: No such file or directory (needed by /usr/bin/x)\n")
        with mock.patch.object(place.subprocess, "run", return_value=mock.Mock(stdout=output)):
            self.assertEqual(place.missing_libraries("/usr/bin/x"), {"libfoo.so.1", "libbar.so.2", "GLIBC_2.38 of libc.so.6"})

    def test_a_link_to_nothing_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, target in (("good", "."), ("bad", "../nothing/x")):
                os.symlink(target, os.path.join(directory, name))
            entries = [{"path": os.path.join(directory, name), "link": target} for name, target in (("good", "."), ("bad", "../nothing/x"))]
            problem, = place.check(entries)
        self.assertRegex(problem, "/bad is a link to ../nothing/x")

    def test_only_the_supplied_ceph_packages_of_one_version_are_accepted(self):
        supplied = {("ceph-common", "2"), ("ceph-osd", "2"), ("ceph-mon", "1")}
        self.assertIsNone(packages.problems({"ceph-common": "2", "ceph-osd": "2"}, supplied))
        self.assertIn("librados2 9", packages.problems({"ceph-common": "2", "librados2": "9"}, supplied))
        self.assertIn("ceph-mon 1", packages.problems({"ceph-common": "2", "ceph-mon": "1"}, supplied))


TOP = '''if(NOT DEFINED CMAKE_INSTALL_PREFIX)
  set(CMAKE_INSTALL_PREFIX "/usr")
endif()

if(CMAKE_INSTALL_COMPONENT STREQUAL "Unspecified" OR NOT CMAKE_INSTALL_COMPONENT)
  file(INSTALL DESTINATION "${CMAKE_INSTALL_PREFIX}/bin" TYPE EXECUTABLE FILES "/b/bin/ceph-osd")
  if(EXISTS "$ENV{DESTDIR}/usr/bin/ceph-osd")
    file(RPATH_CHANGE FILE "$ENV{DESTDIR}/usr/bin/ceph-osd" OLD_RPATH "/b/lib:" NEW_RPATH "")
  endif()
endif()

if(CMAKE_INSTALL_COMPONENT STREQUAL "Unspecified" OR NOT CMAKE_INSTALL_COMPONENT)
  file(INSTALL DESTINATION "${CMAKE_INSTALL_PREFIX}/bin" TYPE EXECUTABLE FILES "/b/bin/ceph-mon")
endif()

if(NOT CMAKE_INSTALL_LOCAL_ONLY)
  include("/b/src/cmake_install.cmake")
endif()
file(WRITE "/b/install_manifest.txt" "")
'''
LIBRARY = '''if(CMAKE_INSTALL_COMPONENT STREQUAL "Unspecified" OR NOT CMAKE_INSTALL_COMPONENT)
  file(INSTALL DESTINATION "/usr/lib" TYPE SHARED_LIBRARY FILES
    "/b/lib/librados.so.2.0.0"
    "/b/lib/librados.so.2"
    )
endif()

if(CMAKE_INSTALL_COMPONENT STREQUAL "Unspecified" OR NOT CMAKE_INSTALL_COMPONENT)
  file(INSTALL DESTINATION "/usr/bin" TYPE EXECUTABLE FILES "/b/bin/rados")
endif()

if(CMAKE_INSTALL_COMPONENT STREQUAL "Unspecified" OR NOT CMAKE_INSTALL_COMPONENT)
  file(INSTALL DESTINATION "/etc/completion" TYPE FILE FILES "/src/completion/rados")
endif()
'''


class BuildDirectoryTests(OwnTests):
    def cache(self, **values):
        lines = ["CMAKE_INSTALL_PREFIX:PATH=/usr", "CMAKE_INSTALL_LIBDIR:PATH=/usr/lib"]
        lines += [name + ":PATH=" + str(value) for name, value in values.items()]
        return own_build.cache(self.file("ceph/build/CMakeCache.txt", "// a comment\n" + "\n".join(lines) + "\n").parent)

    def test_only_the_install_rules_of_a_named_target_run(self):
        build = self.file("b/cmake_install.cmake", TOP).parent
        self.file("b/src/cmake_install.cmake", LIBRARY)
        text = own_build.target_script(build, ["ceph-osd"], "/b")
        self.assertIn('set(CMAKE_INSTALL_PREFIX "/usr")', text)
        self.assertIn("RPATH_CHANGE", text)
        for other in ("ceph-mon", "librados", "include(", "install_manifest"):
            self.assertNotIn(other, text)
        # The script of a subdirectory can stand before the first rule.
        prefix, rules = TOP.split("\n\n", 1)
        first = 'if(NOT CMAKE_INSTALL_LOCAL_ONLY)\n  include("/b/first.cmake")\nendif()\n\n'
        self.file("b/cmake_install.cmake", prefix + "\n\n" + first + rules)
        self.assertEqual(own_build.target_script(build, ["ceph-osd"], "/b"), text)
        # A program and a library of the same name are two targets, and a source
        # file of that name is none.
        program, library = (own_build.target_script(build, [target], "/b") for target in ("rados", "librados"))
        self.assertIn('"/b/bin/rados"', program)
        self.assertNotIn("librados", program)
        self.assertIn("librados.so.2.0.0", library)
        for text in (program, library):
            self.assertNotIn("completion", text)
        self.assertNotIn('"/b/bin/rados"', library)
        with self.assertRaisesRegex(own.Refused, "target ceph\\. "):
            own_build.target_script(build, ["ceph-osd", "ceph"], "/b")

    def test_the_paths_of_the_packages_are_required(self):
        own_build.check_paths(self.cache(), "/usr/lib")
        own_build.check_paths(self.cache(CMAKE_INSTALL_LIBDIR="lib64"), "/usr/lib64")
        for values in ({"CMAKE_INSTALL_PREFIX": "/usr/local"}, {"CMAKE_INSTALL_LIBDIR": "lib64"},
                       {"CMAKE_INSTALL_SYSCONFDIR": "/opt/etc"}):
            with self.subTest(values=values), self.assertRaisesRegex(own.Refused, "-DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_INSTALL_LIBDIR=/usr/lib "):
                own_build.check_paths(self.cache(**values), "/usr/lib")
        # CMake leaves DATADIR empty when it follows DATAROOTDIR.
        own_build.check_paths(self.cache(CMAKE_INSTALL_DATADIR="", CMAKE_INSTALL_DATAROOTDIR="share"), "/usr/lib")
        for values, option in (({"CMAKE_INSTALL_DATADIR": "/opt/data"}, "DATADIR=/usr/share"),
                               ({"CMAKE_INSTALL_DATADIR": "", "CMAKE_INSTALL_DATAROOTDIR": "data"}, "DATADIR=/usr/share"),
                               ({"CMAKE_INSTALL_BINDIR": "/opt/bin"}, "BINDIR=/usr/bin"),
                               ({"CMAKE_INSTALL_SBINDIR": "bin"}, "SBINDIR=/usr/sbin"),
                               ({"CMAKE_INSTALL_LIBEXECDIR": "lib"}, "LIBEXECDIR=/usr/libexec")):
            with self.subTest(values=values), self.assertRaisesRegex(own.Refused, "-DCMAKE_INSTALL_" + option):
                own_build.check_paths(self.cache(**values), "/usr/lib")
        with self.assertRaisesRegex(own.Refused, "CMakeCache"):
            own_build.cache(self.root)

    def test_links_into_the_build_directory_are_found(self):
        for name, target in (("absolute", "/home/me/ceph/build/bin/x"), ("relative", "../../home/me/ceph/build/bin/x"),
                             ("directory", "/home/me/ceph/build"), ("sibling", "/home/me/ceph/build-2/x"),
                             ("library", "librados.so.2"), ("inside", "../lib/x")):
            path = self.root / "out/usr/bin" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)
        self.assertEqual(own_build.links_to(Path("/home/me/ceph/build"), self.root / "out"),
                         ["/usr/bin/absolute", "/usr/bin/directory", "/usr/bin/relative"])

    def test_a_build_of_another_place_needs_its_image(self):
        source = self.root / "ceph"
        build = source / "build"
        here = self.cache(CMAKE_HOME_DIRECTORY=source, CMAKE_CACHEFILE_DIR=build)
        self.assertEqual(own_build.locate(build, here, None), {source: source, build: build})
        there = self.cache(CMAKE_HOME_DIRECTORY="/ceph", CMAKE_CACHEFILE_DIR="/ceph/build")
        self.assertEqual(own_build.locate(build, there, "image"), {source: Path("/ceph"), build: Path("/ceph/build")})
        with self.assertRaisesRegex(own.Refused, "--build-image"):
            own_build.locate(build, there, None)


if __name__ == "__main__":
    unittest.main()
