"""Check config and publication refusal against deliberately wrong evidence."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build
import build_manifest


class ConfigurationTest(unittest.TestCase):
    def test_only_the_six_module_additions_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            valid = ["+" + name + " m" for name in build_manifest.SYMBOLS]
            valid[0] = " " + build_manifest.SYMBOLS[0] + " n -> m"
            valid += ["+" + name + " n" for name in sorted(build_manifest.DISABLED)]
            with patch.object(build_manifest, "WORK", root):
                for lines, accepted in ((valid, True), (valid[1:], False),
                                        (valid + ["+OTHER y"], False),
                                        (valid + ["+UNEXPECTED n"], False),
                                        ([valid[0].replace("m", "y")] + valid[1:], False)):
                    (root / "config-delta").write_text("\n".join(lines) + "\n")
                    if accepted:
                        build_manifest.delta()
                    else:
                        with self.assertRaises(ValueError):
                            build_manifest.delta()

    def test_unconfirmed_vmm_is_not_build_qualification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pilot.json").write_text(json.dumps({"checks": {"desktop": True}}))
            with self.assertRaisesRegex(ValueError, "prerequisites are not confirmed"):
                build.revision(root)


class PublicationTest(unittest.TestCase):
    def test_quick_failure_prevents_push(self):
        with patch.object(sys, "argv", ["build.py", "publish", "--image", "caller/modules"]), \
                patch.object(build, "run", return_value=subprocess.CompletedProcess([], 0, "image-id")) as run, \
                patch.object(build, "quick", side_effect=ValueError("invalid payload")):
            with self.assertRaisesRegex(ValueError, "invalid payload"):
                build.main()
            self.assertFalse(any("push" in call.args[0] for call in run.call_args_list))

    def test_moved_tag_prevents_push(self):
        results = iter(["original-id", "changed-id"])
        with patch.object(sys, "argv", ["build.py", "publish", "--image", "caller/modules"]), \
                patch.object(build, "run", side_effect=lambda args, **kw: subprocess.CompletedProcess(args, 0, next(results))) as run, \
                patch.object(build, "quick", return_value={"passed": True}):
            with self.assertRaisesRegex(ValueError, "tag changed"):
                build.main()
            self.assertFalse(any("push" in call.args[0] for call in run.call_args_list))


if __name__ == "__main__":
    unittest.main()
