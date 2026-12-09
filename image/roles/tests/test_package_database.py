"""Each role image records its own packages, not the source image's."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backend

STATUS = """Package: base-files
Status: install ok installed
Version: 12.4
Description: base
 continued line

Package: ceph-common
Status: install ok installed
Version: 20.2.4-1bookworm

Package: removed-tool
Status: deinstall ok config-files
Version: 1.0

Package: radosgw
Status: install ok installed
Version: 20.2.4-1bookworm
"""


class PackageDatabasePathTests(unittest.TestCase):
    def test_only_the_source_database_is_left_to_the_role_writer(self):
        for path in ('/var/lib/rpm/rpmdb.sqlite', '/var/lib/rpm/.rpm.lock', '/usr/lib/sysimage/rpm/rpmdb.sqlite'):
            self.assertTrue(backend.in_package_database('rpm', path))
        for path in ('/var/lib/rpm', '/var/lib/rpm-state/x', '/usr/bin/rpm', '/var/lib/dpkg/status'):
            self.assertFalse(backend.in_package_database('rpm', path))
        self.assertTrue(backend.in_package_database('deb', '/var/lib/dpkg/status'))
        self.assertFalse(backend.in_package_database('deb', '/var/lib/dpkg/info/ceph-common.list'))
        self.assertFalse(backend.in_package_database('apk', '/lib/apk/db/installed'))
        with self.assertRaisesRegex(RuntimeError, 'No package database'):
            backend.write_package_database('apk', set(), '/nonexistent')


class DpkgStatusTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.status = self.root / 'status'
        self.status.write_text(STATUS)

    def test_keeps_the_installed_stanzas_of_the_role_verbatim(self):
        output = self.root / 'role'
        path = backend.write_dpkg_status({'base-files', 'ceph-common'}, output, str(self.status))
        written = (output / str(self.status).lstrip('/')).read_text()
        self.assertEqual(path, str(self.status))
        self.assertEqual(written, STATUS.split('\n\nPackage: removed-tool')[0] + '\n')
        self.assertNotIn('radosgw', written)

    def test_a_role_package_without_an_installed_record_is_refused(self):
        for selected in ({'ceph-common', 'removed-tool'}, {'ceph-common', 'absent'}):
            with self.subTest(selected=selected), self.assertRaisesRegex(RuntimeError, 'differs'):
                backend.write_dpkg_status(selected, self.root / 'refused', str(self.status))


class RpmDatabaseTests(unittest.TestCase):
    """rpm itself is substituted: the database is a directory whose entries
    the fake rpm lists and removes."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # The writer resolves the database path; so does the fixture.
        self.root = Path(os.path.realpath(self.temporary.name))
        self.source = self.root / 'source-db'
        self.source.mkdir()
        (self.source / 'rpmdb.sqlite').write_bytes(b'db')
        self.installed = ['bash', 'ceph-common', 'ceph-mon', 'gpg-pubkey', 'gpg-pubkey']
        self.erased = []

    def fake_run(self, args):
        if args[:2] == ['rpm', '--eval']:
            return [str(self.source)]
        self.assertEqual(args[1], '--dbpath')
        self.assertNotEqual(args[2], str(self.source), 'the source database must stay unchanged')
        return list(self.installed)

    def fake_subprocess(self, args, check, stdout=None):
        self.assertTrue(check)
        if args[0] == 'rpm':
            self.assertEqual(args[3:9], ['-e', '--justdb', '--nodeps', '--noscripts', '--notriggers', '--allmatches'])
            self.erased.extend(args[9:])
            self.installed = [name for name in self.installed if name not in args[9:]]
        else:
            self.assertEqual(args[0], 'rpmdb')
            self.assertIn('--rebuilddb', args)

    def write(self, selected):
        with mock.patch.object(backend, 'run', self.fake_run), \
                mock.patch.object(backend.subprocess, 'run', self.fake_subprocess):
            return backend.write_rpm_database(selected, self.root / 'role')

    def test_removes_only_records_outside_the_role_and_copies_the_result(self):
        path = self.write({'bash', 'ceph-common'})
        self.assertEqual(path, str(self.source))
        self.assertEqual(self.erased, ['ceph-mon', 'gpg-pubkey'])
        copied = self.root / 'role' / str(self.source).lstrip('/') / 'rpmdb.sqlite'
        self.assertEqual(copied.read_bytes(), b'db')
        self.assertEqual(copied.stat().st_mode & 0o777, 0o644)

    def test_missing_or_remaining_packages_are_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'lacks role packages: absent'):
            self.write({'bash', 'absent'})
        self.assertEqual(self.erased, [])
        original = self.fake_subprocess
        self.fake_subprocess = lambda args, check, stdout=None: None if args[0] == 'rpm' else original(args, check)
        with self.assertRaisesRegex(RuntimeError, 'differs from the role packages'):
            self.write({'bash'})


if __name__ == '__main__':
    unittest.main()
