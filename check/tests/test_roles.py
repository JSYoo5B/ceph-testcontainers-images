"""Routing tests use distinct role references so all cannot hide a fallback."""
from pathlib import Path
import unittest

from check import role_check
from ci import publish
from roles import contract

class RoleSelectionTests(unittest.TestCase):
    def test_diagnostic_decoder_follows_source_availability_only_in_client(self):
        self.assertIn('ceph-dencoder',contract.executables('client',{'ceph-dencoder'}))
        self.assertNotIn('ceph-dencoder',contract.executables('client',set()))
        self.assertNotIn('ceph-dencoder',contract.executables('essential',{'ceph-dencoder'}))
        self.assertTrue(contract.permits_path('client','/usr/bin/ceph-dencoder',{'ceph-dencoder'}))
        self.assertFalse(contract.permits_path('essential','/usr/bin/ceph-dencoder',{'ceph-dencoder'}))

    def test_an_optional_tool_in_another_roles_package_stays_excluded(self):
        bins = {'ceph', 'ceph-dencoder', 'cephfs-table-tool'}
        selected = contract.executables('client', set())
        self.assertFalse(contract.permits_path('client', '/usr/bin/ceph-dencoder', bins, selected))
        self.assertTrue(contract.permits_path('client', '/usr/bin/ceph-dencoder', bins,
                                             selected | {'ceph-dencoder'}))

    def test_client_map_diagnostics_preserve_executable_boundaries(self):
        tools = {'crushtool', 'osdmaptool'}
        self.assertTrue(tools <= contract.executables('client', set()))
        self.assertIn('crushtool', contract.executables('essential', set()))
        for role in ('cephfs', 'rbd-aux', 'rgw'):
            self.assertTrue(tools.isdisjoint(contract.executables(role, tools)))
        for name in tools:
            self.assertTrue(contract.permits_path('client', '/usr/bin/'+name, tools))
        for name in ('ceph-osd', 'ceph-mon', 'ceph-mgr', 'radosgw-admin'):
            self.assertFalse(contract.permits_path('client', '/usr/bin/'+name, {name}))

    def test_ordinary_rbd_has_no_auxiliary_or_rgw_requirement(self):
        images = {'essential':'core', 'client':'toolkit'}
        self.assertEqual(role_check.runtime_sets(images,'rbd'), {'mixed':images})
        with self.assertRaises(role_check.CheckError):
            role_check.runtime_sets({'essential':'core'},'rbd')

    def test_rgw_does_not_inherit_generic_client(self):
        images = {'essential':'core', 'rgw':'gateway-and-admin'}
        self.assertEqual(role_check.runtime_sets(images,'rgw-multisite'), {'mixed':images})

    def test_all_and_mixed_are_independent(self):
        images = {r:r for r in contract.ROLES}
        images['all'] = 'complete'
        sets = role_check.runtime_sets(images,'rbd')
        self.assertEqual(sets['mixed'],{r:r for r in contract.ROLES})
        self.assertEqual(sets['all'],{r:'complete' for r in contract.ROLES})
        with self.assertRaises(role_check.CheckError):
            role_check.runtime_sets({'essential':'core','control':'old'},'rbd')

    def test_every_existing_scenario_has_an_explicit_requirement_set(self):
        self.assertEqual(set(contract.SCENARIOS),set(role_check.suite.SCENARIOS))
        self.assertIn('rbd-aux',contract.required(['rbd-snapshot-mirror']))
        self.assertNotIn('rbd-aux',contract.required(['rbd-backup']))

    def test_publication_uses_the_default_role_tags(self):
        self.assertEqual(publish.active_roles('debian-12'),contract.ROLES+('all',))
        self.assertEqual(publish.active_roles('ubuntu-24.04'),contract.ROLES+('all',))
        self.assertEqual(publish.active_roles('official'),contract.ROLES+('all','mgr-modules'))
        self.assertEqual(publish.release_tag('20.2.4','official','mgr-modules'),
                         publish.REGISTRY+':official-20.2.4-mgr-modules')
        self.assertEqual(publish.release_tag('20.2.6','ubuntu-24.04','rgw'),publish.REGISTRY+':ubuntu24.04-20.2.6-rgw')
        self.assertEqual(publish.release_tag('19.2.5','official','all'),publish.REGISTRY+':official-19.2.5-all')

class VersionDiagnosticsTests(unittest.TestCase):
    def test_python_diagnostics_do_not_corrupt_version_records(self):
        import subprocess
        import tempfile
        script = (role_check.HERE/'check-runtime.sh').read_text()
        function = script[script.index('version() {'):script.index('# The Go kernel')]
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder)/'ceph'
            binary.write_text('#!/bin/sh\necho "SyntaxWarning: dependency diagnostic"\necho "ceph version 19.2.4 (abcdef) squid (stable)"\n')
            binary.chmod(0o755)
            result = subprocess.run(['sh','-c','work="$1"\nexternal_command() { return 0; }\n'+function+'\nversion "$2"\nprintf "CHECK\\tpassed\\tversion\\n"', 'probe',folder,str(binary)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        checks,versions = role_check.parse_probe(result.stdout)
        self.assertEqual([v['release'] for v in versions.values()],['19.2.4'])
        self.assertIn('SyntaxWarning',result.stdout)


class BuildIDPruningTests(unittest.TestCase):
    def test_excluded_binary_cannot_return_through_a_build_id_link(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            alias = Path(folder)/'build-id'
            alias.symlink_to('/usr/bin/radosgw-admin')
            self.assertFalse(contract.permits_path('client',str(alias),{'radosgw-admin'}))
            self.assertTrue(contract.permits_path('rgw',str(alias),{'radosgw-admin'}))
        self.assertFalse(contract.permits_path('essential','/usr/bin/rbd',{'rbd'}))
        self.assertTrue(contract.permits_path('client','/usr/bin/rbd',{'rbd'}))

if __name__ == "__main__":
    unittest.main()
