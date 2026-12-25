"""The role that each optional tool belongs to, in the contract and in the packages."""
from pathlib import Path
import unittest

import backend as backends
import contract
import package_roles

JOURNAL_TOOL = 'cephfs-journal-tool'
# Upstream v20.2.4 src/tools/cephfs/CMakeLists.txt links cephfs-journal-tool
# against librados, the static mds/osdc/global libraries and libblkid; the
# static libraries fold into the executable and libceph-common.so comes from
# the global target. This is fixture data, not a substitute for the loader
# check that runs in the built image (see check-runtime.sh version checks).
JOURNAL_TOOL_LIBRARIES = {
    'libceph-common.so.2': 'ceph-common',
    'librados.so.2': 'librados2',
    'libblkid.so.1': 'libblkid1',
}


def fixture_inventory():
    """A deb-shaped package inventory with the ownership the contract relies on."""
    owned = {
        'ceph-common': ['/usr/bin/ceph', '/usr/bin/ceph-conf', '/usr/bin/rados', '/usr/bin/rbd',
                        '/usr/bin/ceph-dencoder', '/usr/bin/cephfs-journal-tool',
                        '/usr/bin/cephfs-table-tool', '/usr/bin/cephfs-data-scan',
                        '/usr/lib/x86_64-linux-gnu/ceph/libceph-common.so.2'],
        'librados2': ['/usr/lib/x86_64-linux-gnu/librados.so.2'],
        'libblkid1': ['/lib/x86_64-linux-gnu/libblkid.so.1'],
        'python3-cephfs': ['/usr/lib/python3/dist-packages/cephfs.so'],
        'ceph-mds': ['/usr/bin/ceph-mds'],
        'cephfs-mirror': ['/usr/bin/cephfs-mirror'],
        'ceph-mon': ['/usr/bin/ceph-mon', '/usr/bin/ceph-monstore-tool', '/usr/bin/ceph-authtool', '/usr/bin/monmaptool', '/usr/bin/crushtool',
                     '/usr/bin/osdmaptool'],
        'ceph-mgr': ['/usr/bin/ceph-mgr'],
        'ceph-osd': ['/usr/bin/ceph-osd', '/usr/bin/ceph-bluestore-tool', '/usr/bin/ceph-objectstore-tool'],
        'ceph-base': ['/usr/bin/ceph-kvstore-tool'],
        'rbd-mirror': ['/usr/bin/rbd-mirror'],
        'ceph-immutable-object-cache': ['/usr/bin/ceph-immutable-object-cache'],
        'ceph-radosgw': ['/usr/bin/radosgw', '/usr/bin/radosgw-admin'],
        'radosgw': ['/usr/bin/radosgw', '/usr/bin/radosgw-admin'],
        'libradosstriper1': [],
        'cryptsetup': ['/usr/sbin/cryptsetup'],
        'cryptsetup-bin': ['/usr/sbin/cryptsetup'],
    }
    depends = {
        'ceph-common': ['librados2', 'libblkid1'],
        'ceph-mds': ['ceph-base'], 'ceph-base': ['ceph-common'],
        'cephfs-mirror': ['ceph-common'], 'python3-cephfs': ['librados2'],
        'ceph-mon': ['ceph-base'], 'ceph-mgr': ['ceph-base'], 'ceph-osd': ['ceph-base'],
        'rbd-mirror': ['ceph-common'], 'ceph-immutable-object-cache': ['ceph-common'],
        'ceph-radosgw': ['ceph-common'], 'radosgw': ['ceph-common'], 'cryptsetup-bin': [], 'libradosstriper1': ['librados2'], 'cryptsetup': [],
        'librados2': [], 'libblkid1': [],
    }
    inventory = {name: {'files': files, 'licenses': set()} for name, files in owned.items()}
    def closure(names):
        selected, todo = set(), list(names)
        while todo:
            name = todo.pop()
            if name not in selected:
                selected.add(name)
                todo.extend(depends[name])
        return selected
    return inventory, closure


class CephfsRecoveryToolTests(unittest.TestCase):
    """cephfs-journal-tool belongs to the cephfs role only (Refs ceph-testcontainers-go#67)."""

    def test_selected_for_cephfs_and_the_all_union(self):
        self.assertIn(JOURNAL_TOOL, contract.executables('cephfs', set()))
        union = set().union(*(contract.executables(role, set()) for role in contract.ROLES))
        self.assertIn(JOURNAL_TOOL, union)

    def test_not_selected_for_other_roles(self):
        available = {JOURNAL_TOOL}
        for role in ('essential', 'client', 'rbd-aux', 'rgw'):
            with self.subTest(role=role):
                self.assertNotIn(JOURNAL_TOOL, contract.executables(role, available))
                self.assertFalse(contract.permits_path(role, '/usr/bin/'+JOURNAL_TOOL, available))
        self.assertTrue(contract.permits_path('cephfs', '/usr/bin/'+JOURNAL_TOOL, available))

    def test_metadata_recovery_tools_are_selected(self):
        for name in ('cephfs-table-tool', 'cephfs-data-scan'):
            self.assertIn(name, contract.executables('cephfs', {name}))
            self.assertTrue(contract.permits_path('cephfs', '/usr/bin/'+name, {name}))

    def role_file_lists(self, backend='deb'):
        """Runs the production file-selection step with runtime.configure's path filter."""
        inventory, closure = fixture_inventory()
        roots = backends.roots(backend, {})
        ceph_bins = {Path(p).name for name, pkg in inventory.items() for p in pkg['files']
                     if str(Path(p).parent) in ('/usr/bin', '/usr/sbin', '/bin', '/sbin')}
        executables = {role: contract.executables(role, contract.OPTIONAL_EXECUTABLES.get(role, ()))
                       for role in contract.ROLES}
        include_path = lambda role, path: contract.permits_path(role, path, ceph_bins)
        return {role: package_roles.role_files(role, inventory, closure(roots[role]), set(), include_path)
                for role in contract.ROLES}, executables, inventory, closure, roots

    def test_role_file_lists_contain_the_tool_only_in_cephfs(self):
        for backend in ('deb', 'rpm'):
            files, *_ = self.role_file_lists(backend)
            with self.subTest(backend=backend):
                self.assertIn('/usr/bin/'+JOURNAL_TOOL, files['cephfs'])
                for role in ('essential', 'client', 'rbd-aux', 'rgw'):
                    self.assertNotIn('/usr/bin/'+JOURNAL_TOOL, files[role])
                for name in ('cephfs-table-tool', 'cephfs-data-scan'):
                    self.assertIn('/usr/bin/'+name, files['cephfs'])

    def test_tool_library_closure_is_covered_like_other_executables(self):
        """Every library the tool needs is in the cephfs list, as for ceph-mds and cephfs-mirror."""
        files, executables, inventory, closure, roots = self.role_file_lists('deb')
        owners = {path: name for name, pkg in inventory.items() for path in pkg['files']}
        listed = {Path(p).name: p for p in files['cephfs']}
        for library, package in JOURNAL_TOOL_LIBRARIES.items():
            with self.subTest(library=library):
                self.assertIn(library, listed)
                self.assertEqual(owners[listed[library]], package)
                self.assertIn(package, closure(roots['cephfs']))
        for name in executables['cephfs']:
            if name not in ('ceph', 'ceph-conf'):
                self.assertIn('/usr/bin/'+name, files['cephfs'])
        # The tool's own owning package is already a cephfs root dependency.
        self.assertEqual(owners['/usr/bin/'+JOURNAL_TOOL], 'ceph-common')
        self.assertIn('ceph-common', closure(roots['cephfs']))

    def test_other_role_file_lists_are_not_enlarged(self):
        """The tool's absence from other roles is the only difference introduced by the selection."""
        files, *_ = self.role_file_lists('deb')
        extra = {'/usr/bin/'+JOURNAL_TOOL}
        for role in ('essential', 'client', 'rbd-aux', 'rgw'):
            self.assertTrue(extra.isdisjoint(files[role]))


BLUESTORE_TOOL = 'ceph-bluestore-tool'


class BlueStoreToolTests(unittest.TestCase):
    """ceph-bluestore-tool belongs to the essential role (Refs #24)."""

    def test_selected_for_essential(self):
        self.assertIn(BLUESTORE_TOOL, contract.executables('essential', set()))
        self.assertTrue(contract.permits_path('essential', '/usr/bin/'+BLUESTORE_TOOL, {BLUESTORE_TOOL}))

    def test_not_selected_for_other_roles(self):
        for role in ('client', 'cephfs', 'rbd-aux', 'rgw'):
            with self.subTest(role=role):
                self.assertNotIn(BLUESTORE_TOOL, contract.executables(role, {BLUESTORE_TOOL}))
                self.assertFalse(contract.permits_path(role, '/usr/bin/'+BLUESTORE_TOOL, {BLUESTORE_TOOL}))

    def test_osd_package_keeps_the_selected_store_tools(self):
        files, *_ = CephfsRecoveryToolTests.role_file_lists(self, 'deb')
        self.assertIn('/usr/bin/'+BLUESTORE_TOOL, files['essential'])
        self.assertIn('/usr/bin/ceph-objectstore-tool', files['essential'])
        for role in ('client', 'cephfs', 'rbd-aux', 'rgw'):
            self.assertNotIn('/usr/bin/'+BLUESTORE_TOOL, files[role], role)

    def test_alpine_installs_the_package_that_holds_it(self):
        for major in ('18', '19'):
            tools = 'ceph' + major + '-osd-tools'
            found = backends.roots('apk', {'ceph' + major + '-common': {}})
            self.assertEqual([role for role, roots in found.items() if tools in roots], ['essential'])
        for names in ((), ('ceph18-common', 'ceph19-common')):
            with self.subTest(names=names), self.assertRaisesRegex(RuntimeError, 'one Ceph major version'):
                backends.roots('apk', dict.fromkeys(names, {}))


class OfflineStoreToolTests(unittest.TestCase):
    TOOLS = {'ceph-objectstore-tool', 'ceph-kvstore-tool', 'ceph-monstore-tool'}

    def test_store_tools_stay_in_essential_and_all_only(self):
        self.assertTrue(self.TOOLS <= contract.executables('essential', set()))
        files, _, inventory, closure, roots = CephfsRecoveryToolTests.role_file_lists(self)
        owners = {p: name for name, pkg in inventory.items() for p in pkg['files']}
        for tool, package in (('ceph-objectstore-tool', 'ceph-osd'),
                              ('ceph-kvstore-tool', 'ceph-base'),
                              ('ceph-monstore-tool', 'ceph-mon')):
            path = '/usr/bin/' + tool
            self.assertEqual(owners[path], package)
            self.assertIn(package, closure(roots['essential']))
            self.assertIn(path, files['essential'])
            self.assertIn(path, set().union(*files.values()))
            for role in ('client', 'cephfs', 'rbd-aux', 'rgw', 'mgr-modules'):
                self.assertNotIn(tool, contract.executables(role, self.TOOLS))
                self.assertFalse(contract.permits_path(role, path, self.TOOLS))
                if role in files:
                    self.assertNotIn(path, files[role])

    def test_alpine_selects_the_utils_package_only_for_cephfs(self):
        found = backends.roots('apk', {'ceph19-common': {}})
        self.assertIn('ceph19-utils', found['cephfs'])
        for role, packages in found.items():
            if role != 'cephfs':
                self.assertNotIn('ceph19-utils', packages)

    def test_osdomap_is_not_a_uniform_supported_capability(self):
        for role in contract.ROLES + ('mgr-modules',):
            self.assertNotIn('ceph-osdomap-tool', contract.executables(role, {'ceph-osdomap-tool'}))
