"""The extraction of a source image with the user's own packages or files."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from roles import contract, extract
import runtime

RECORD = {"files": [{"path": "/usr/bin/ceph-osd", "status": "replaced"},
                    {"path": "/usr/lib/libmine.so", "status": "new", "roles": ["client", "essential"]}]}


class OwnCephTests(unittest.TestCase):
    def tags(self, own=False, role=None, release="20.2.6"):
        source = {"resolved_image": "sha256:1", "architecture": "amd64", "base": "ubuntu24.04", "release": release, "own": own}
        plan = {"source_image": "sha256:1", "oci_architecture": "amd64", "ceph_version": "v",
                "roles": dict.fromkeys(contract.ROLES + ("all",))}
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "plan.json").write_text(json.dumps(plan))
            return extract.prepare_plan(SimpleNamespace(output_name=None, role=role), Path(directory), Path(directory),
                                        {"source": source})[1]

    def test_a_new_file_belongs_to_its_assigned_roles_only(self):
        paths = runtime.supplied_paths(RECORD, contract.ROLES)
        self.assertEqual({role for role, files in paths.items() if files}, {"client", "essential"})
        self.assertEqual(paths["client"], {"/usr/lib/libmine.so"})

    def test_the_notice_says_that_files_were_supplied(self):
        notice = runtime.supplied_source_notice(lambda source, version: source + version, "image", "version")
        self.assertIn("supplied.json", notice)
        self.assertTrue(notice.endswith("imageversion"))

    def test_the_default_name_tells_own_images_apart(self):
        self.assertEqual(self.tags()["rgw"], "ceph-testcontainers:ubuntu24.04-20.2.6-rgw")
        self.assertEqual(self.tags(own=True, release="20.2.6~x+1")["rgw"], "ceph-testcontainers:ubuntu24.04-20.2.6-x-1-own-rgw")

    def test_one_role_can_be_extracted(self):
        self.assertEqual(list(self.tags(role="client")), ["client"])
        self.assertEqual(set(self.tags()), set(contract.ROLES + ("all",)))
        with self.assertRaisesRegex(extract.BuildError, "no role mgr-modules; choose from essential"):
            self.tags(role="mgr-modules")


if __name__ == "__main__":
    unittest.main()
