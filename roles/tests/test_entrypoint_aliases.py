"""Preserve real generated source links; no native daemon execution is claimed."""
from pathlib import Path
from contextlib import ExitStack
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import assemble
import analyze
import backend
import contract
import package_roles
import runtime


class EntrypointAliasTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.source = Path(self.temporary.name) / 'source'
        self.bin = self.source / 'usr/bin'
        self.alternatives = self.source / 'etc/alternatives'
        self.bin.mkdir(parents=True)
        self.alternatives.mkdir(parents=True)
        self.entry = self.bin / 'ceph-osd'
        self.middle = self.alternatives / 'ceph-osd'
        self.target = self.bin / 'ceph-osd-classic'
        self.target.write_bytes(b'#!/bin/sh\nexit 0\n')
        self.target.chmod(0o751)
        self.entry.symlink_to('../../etc/alternatives/ceph-osd')
        self.middle.symlink_to('../../usr/bin/ceph-osd-classic')

    def aliases(self):
        return runtime.required_entrypoint_aliases({'essential': (str(self.entry),)})

    def materializer(self, name):
        # A real temporary assembly root; no copy/stat or symlink semantics
        # are substituted. Host-system ancestors are already visited so their
        # privileged metadata is outside this fixture.
        materializer = assemble.Materializer(Path(self.temporary.name) / name)
        materializer.copied.update(str(p) for p in self.source.parents)
        return materializer

    def test_generated_alias_is_required_even_when_only_target_is_package_owned(self):
        self.assertEqual(self.aliases(), {str(self.entry)})
        self.assertEqual(runtime.required_entrypoint_aliases({'essential': (str(self.target),)}), set())
        materializer = self.materializer('materialized')
        required = {'essential': (str(self.entry),)}
        # The one package-owned file does not include the
        # update-alternatives-generated entrypoint.
        materializer.copy_path(str(self.target))
        owned = {str(self.target)}
        members = {p: {'essential'} for p in package_roles.plan_source_paths(owned, set(), materializer)}
        with self.assertRaisesRegex(RuntimeError, 'does not include required executable'):
            package_roles.validate_executables(materializer, members, required)
        for alias in self.aliases():
            materializer.copy_path(alias)
        members = {p: {'essential'} for p in package_roles.plan_source_paths(
            owned | self.aliases(), set(), materializer)}
        package_roles.validate_executables(materializer, members, required)
        copied = materializer.destination(str(self.target))
        self.assertEqual(copied.read_bytes(), self.target.read_bytes())
        self.assertEqual(copied.stat().st_mode & 0o777, 0o751)
        self.assertEqual(os.readlink(materializer.destination(str(self.entry))), os.readlink(self.entry))
        self.assertEqual(os.readlink(materializer.destination(str(self.middle))), os.readlink(self.middle))

    def test_missing_nonexecutable_and_cyclic_targets_are_refused(self):
        self.target.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, 'missing/non-executable'):
            self.aliases()
        self.target.unlink()
        with self.assertRaisesRegex(RuntimeError, 'missing/non-executable'):
            self.aliases()
        self.target.symlink_to('ceph-osd')
        with self.assertRaisesRegex(RuntimeError, 'cyclic'):
            self.aliases()

    def test_rpm_configure_materializes_the_same_generated_alias_as_planning(self):
        copying = self.source / 'COPYING'
        copying.write_text('license fixture')
        tree = self.source / 'certs'
        tree.mkdir()
        certificate = tree / 'root.pem'
        certificate.write_text('certificate fixture')
        bytecode = tree / 'skip.pyc'
        bytecode.touch()
        inventory = {'ceph-osd-classic': {'files': [str(self.target)], 'licenses': set()}}
        def query(*args):
            # Only RPM metadata is substituted. Configure, filesystem copying,
            # alternatives resolution and final executable validation are real.
            if args[0] == 'dnf':
                return ['ceph-osd-classic']
            if args[:2] == ('rpm', '-ql'):
                return [str(self.target)]
            if 'FILENAMES' in args[3]:
                return []
            return ['ceph-osd-classic-21.2.0']
        with ExitStack() as stack:
            for module, name, value in ((analyze, 'EXTRA_FILES', (str(copying),)),
                    (analyze, 'EXTRA_TREES', (str(tree),)),
                    (backend, 'load', lambda *_: (inventory, set, ())),
                    (backend, 'roots', lambda *_: {'essential': ('ceph-osd-classic',)}),
                    (contract, 'ROLES', ('essential',)), (contract, 'UTILITIES', {}),
                    (runtime.ceph_license, 'CANDIDATES', (str(copying),)),
                    (runtime.shutil, 'which', lambda name: str(self.entry) if name == 'ceph-osd' else None)):
                stack.enter_context(mock.patch.object(module, name, value))
            stack.enter_context(mock.patch.dict(contract.EXECUTABLES, {'essential': {'ceph-osd'}}))
            stack.enter_context(mock.patch.dict(os.environ, {'RESTORE_CEPH_LICENSE': ''}))
            build = runtime.configure('rpm')
        # The build names what it uses; nothing was configured elsewhere.
        self.assertEqual((build.inventory, build.base, build.roles), (inventory, (), ('essential',)))
        self.assertEqual(build.root_packages, {'essential': ('ceph-osd-classic',)})
        self.assertEqual(build.required_executables, {'essential': (str(self.entry),)})
        self.assertEqual(build.copying, str(copying))
        self.assertIn(str(self.entry), build.extra_paths)
        self.assertIs(build.extra_paths, build.materialize.keywords['extra_paths'])
        materializer = self.materializer('rpm-materialized')
        with mock.patch.object(assemble, 'query', query), \
                mock.patch.object(assemble, 'WRITABLE_DIRS', ()), mock.patch('sys.stdout'):
            build.materialize(materializer, ('ceph-osd-classic',))
        members = {p: {'essential'} for p in package_roles.plan_source_paths(
            {str(self.target)} | build.extra_paths, set(), materializer)}
        package_roles.validate_executables(materializer, members, build.required_executables)
        for path in (copying, certificate, bytecode):
            destination = materializer.destination(str(path))
            self.assertEqual(destination.relative_to(materializer.root).as_posix() in members, path != bytecode)
            self.assertEqual(destination.is_file(), path != bytecode)
        self.assertTrue(materializer.destination(str(self.entry)).is_file())
        self.assertTrue(materializer.destination(str(self.middle)).is_symlink())
        self.assertEqual(materializer.destination(str(self.target)).read_bytes(), self.target.read_bytes())

    def test_distribution_keeps_restored_copying_outside_the_package_inventory(self):
        docs = self.source / 'usr/share/doc/ceph'
        docs.mkdir(parents=True)
        copying, other = docs / 'COPYING', docs / 'manual'
        copying.write_bytes(b'license')
        other.write_bytes(b'manual')
        materializer = self.materializer('deb-materialized')
        with mock.patch.object(analyze, 'OMIT', (str(docs),)), mock.patch.object(assemble, 'WRITABLE_DIRS', ()):
            runtime.assemble_installed(materializer, (), {}, set, {str(copying), str(other)}, str(copying))
        self.assertEqual(materializer.destination(str(copying)).read_bytes(), b'license')
        self.assertFalse(materializer.destination(str(other)).exists())

    def test_a_license_restore_that_restores_nothing_adds_no_supplement(self):
        copying = self.source / 'COPYING'
        copying.write_text('license fixture')
        for supplement in (None, {'schema': 1}):
            with self.subTest(supplement=supplement), ExitStack() as stack:
                for module, name, value in ((backend, 'load', lambda *_: ({}, set, ())),
                        (backend, 'roots', lambda *_: {'essential': ()}), (contract, 'ROLES', ('essential',)), (contract, 'UTILITIES', {}),
                        (runtime.ceph_license, 'CANDIDATES', (str(copying),)),
                        (runtime.ceph_license, 'restore', lambda *_: supplement),
                        (runtime.subprocess, 'check_output', lambda *_, **__: 'ceph version 20.2.4'),
                        (runtime.shutil, 'which', lambda name: None)):
                    stack.enter_context(mock.patch.object(module, name, value))
                stack.enter_context(mock.patch.dict(os.environ, {'RESTORE_CEPH_LICENSE': '20.2.4'}))
                notices = runtime.configure('rpm').notices
                if supplement is None:
                    self.assertNotIn('license-supplement.json', notices)
                else:
                    self.assertEqual(json.loads(notices['license-supplement.json']), supplement)

    def test_only_the_essential_implementation_is_allowed_not_other_ceph_commands(self):
        bins = {'ceph-osd-classic', 'radosgw-admin', 'ceph-mds', 'rbd-mirror'}
        self.assertEqual(contract.implementation_names('essential', bins), {'ceph-osd-classic'})
        self.assertNotIn('ceph-osd-classic', contract.EXECUTABLES['essential'])
        for role in contract.ROLES:
            self.assertEqual(contract.permits_path(role, '/usr/bin/ceph-osd-classic', bins),
                             role == 'essential')
        for command in ('radosgw-admin', 'ceph-mds', 'rbd-mirror'):
            self.assertFalse(contract.permits_path('essential', '/usr/bin/' + command, bins))
        # Match the source's Linux target path without writing /usr/bin on the
        # test host. realpath resolves this actual temporary link to that path.
        linux_target_alias = self.source / 'build-id'
        linux_target_alias.symlink_to('/usr/bin/ceph-osd-classic')
        for role in contract.ROLES:
            self.assertEqual(contract.permits_path(role, str(linux_target_alias), bins),
                             role == 'essential')

    def test_files_of_an_unselected_executable_stay_out_of_every_role(self):
        bins = {'ceph-post-file', 'ceph'}
        data = sorted(contract.EXECUTABLE_DATA['ceph-post-file'])
        self.assertIn('/usr/share/ceph/id_rsa_drop.ceph.com', data)
        for role in contract.ROLES + tuple(contract.OPTIONAL_ROLES):
            self.assertNotIn('ceph-post-file', contract.executables(role, bins))
            for path in data + ['/usr/bin/ceph-post-file']:
                with self.subTest(role=role, path=path):
                    self.assertFalse(contract.permits_path(role, path, bins))
            # Neighbouring files of the same directory stay.
            self.assertTrue(contract.permits_path(role, '/usr/share/ceph/mgr/mgr_module.py', bins))
        # A role that selected the executable would keep its files.
        selected = {'ceph', 'ceph-post-file'}
        for path in data:
            self.assertTrue(contract.permits_path('client', path, bins, selected))


class SplitMGRPackageRootsTests(unittest.TestCase):
    def test_split_installed_modules_are_selected_only_for_essential(self):
        with mock.patch.dict(os.environ, {'CEPH_MGR_PACKAGES': ''}):
            for kind in ('deb', 'rpm'):
                for package in backend.SPLIT_MGR_PACKAGES:
                    with self.subTest(kind=kind, package=package):
                        absent = backend.roots(kind, {})
                        self.assertNotIn(package, absent['essential'])
                        present = backend.roots(kind, {package: {}})
                        self.assertIn(package, present['essential'])
                        for role in contract.ROLES:
                            if role != 'essential':
                                self.assertNotIn(package, present[role])

    def test_split_packages_cover_the_required_moved_modules(self):
        self.assertEqual(backend.SPLIT_MGR_PACKAGES, ('ceph-mgr-mirroring', 'ceph-mgr-snap-schedule'))

    def test_exact_apt_pins_become_installed_names_without_duplicate_roots(self):
        pins = 'ceph-mgr-mirroring=21.2.0-1bookworm ceph-mgr-snap-schedule=21.2.0-1bookworm'
        with mock.patch.dict(os.environ, {'CEPH_MGR_PACKAGES': pins}):
            roots = backend.roots('deb', {'ceph-mgr-mirroring': {}, 'ceph-mgr-snap-schedule': {}})
            for package in backend.SPLIT_MGR_PACKAGES:
                self.assertEqual(roots['essential'].count(package), 1)
            self.assertFalse(any('=' in name for name in roots['essential']))
        for invalid in ('ceph-mgr-mirroring=', '--option', 'ceph-mgr-mirroring=bad;command'):
            with self.subTest(invalid=invalid), mock.patch.dict(os.environ, {'CEPH_MGR_PACKAGES': invalid}):
                with self.assertRaisesRegex(RuntimeError, 'name/version pin'):
                    backend.roots('deb')



if __name__ == '__main__':
    unittest.main()
