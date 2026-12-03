"""Exercise refusal and ownership behavior; no fake result is kernel ABI evidence."""

import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runtime
from contract import PILOT


class Kernel:
    """Only residency, boot changes and syscall outcomes are substituted."""

    def __init__(self, fail=None, interrupted=False):
        self.modules = set()
        self.calls = []
        self.boot_id = "boot-one"
        self.fail = fail
        self.interrupted = interrupted

    def boot(self):
        return self.boot_id

    def baseline(self):
        return {"modules": sorted(self.modules), "taint": "0"}

    def resident(self, name):
        return name in self.modules

    def admit(self, manifest):
        return self.boot()

    def load(self, path):
        name = path.stem
        self.calls.append(name)
        # Intent must already be durable at syscall entry, even on interruption.
        record = json.loads((self.state / "state.json").read_text())
        if record["modules"][name]["phase"] != "intent":
            raise AssertionError("missing load intent")
        if self.interrupted:
            raise OSError("lost helper")
        if name == self.fail:
            return 1, "denied"
        self.modules.add(name)
        return 0, ""


def manifest(names):
    return {"input_revision": "inputs", "set": "krbd", "modules": [
        {"name": name, "path": name + ".ko", "sha256": "bytes-" + name} for name in names]}


class JournalTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        self.kernel = Kernel()
        self.kernel.state = self.state

    def load(self, names):
        return runtime.load_modules(self.state, manifest(names), self.state, self.kernel)

    def test_partial_load_preserves_providers_and_retry_baseline(self):
        self.kernel.fail = "libceph"
        with self.assertRaisesRegex(ValueError, "load failed"):
            self.load(["krb5", "krb5enc", "libceph", "rbd"])
        self.assertEqual(self.kernel.calls, ["krb5", "krb5enc", "libceph"])
        before = json.loads((self.state / "state.json").read_text())
        self.assertEqual(before["modules"]["krb5"]["phase"], "resident")
        self.assertEqual(before["modules"]["libceph"]["phase"], "absent")
        self.kernel.fail = None
        after = self.load(["krb5", "krb5enc", "libceph", "rbd"])
        self.assertEqual(before["baseline"], after["baseline"])
        self.assertEqual(after["attempts"][2]["error"], "denied")
        self.assertEqual(after["attempts"][2]["phase"], "absent")
        self.assertEqual(self.kernel.calls, ["krb5", "krb5enc", "libceph", "libceph", "rbd"])

    def test_two_client_sets_reuse_only_recorded_provider_bytes(self):
        self.load(["krb5", "krb5enc", "libceph", "rbd"])
        self.load(["krb5", "krb5enc", "libceph", "ceph"])
        self.assertEqual(self.kernel.calls, ["krb5", "krb5enc", "libceph", "rbd", "ceph"])
        changed = manifest(["libceph"])
        changed["modules"][0]["sha256"] = "different build"
        with self.assertRaisesRegex(ValueError, "unverified provenance"):
            runtime.load_modules(self.state, changed, self.state, self.kernel)

    def test_preexisting_module_is_never_claimed_or_used_as_provenance(self):
        self.kernel.modules.add("libceph")
        with self.assertRaisesRegex(ValueError, "unverified provenance"):
            self.load(["libceph", "rbd"])
        self.assertEqual(self.kernel.calls, [])
        self.assertFalse((self.state / "state.json").exists())

    def test_later_provider_conflict_prevents_every_insertion(self):
        self.kernel.modules.add("libceph")
        with self.assertRaisesRegex(ValueError, "unverified provenance"):
            self.load(["krb5", "krb5enc", "libceph", "rbd"])
        self.assertEqual(self.kernel.calls, [])
        self.assertFalse((self.state / "state.json").exists())

    def test_other_set_interrupted_intent_prevents_every_insertion(self):
        self.kernel.interrupted = True
        with self.assertRaisesRegex(ValueError, "load interrupted"):
            self.load(["dm_delay"])
        before = (self.state / "state.json").read_bytes()
        self.kernel.interrupted = False
        self.kernel.calls.clear()
        with self.assertRaisesRegex(ValueError, "unreconciled"):
            self.load(["krb5", "krb5enc", "libceph", "rbd"])
        self.assertEqual(self.kernel.calls, [])
        self.assertEqual((self.state / "state.json").read_bytes(), before)

    def test_status_exposes_denial_then_preserves_history_after_retry(self):
        self.kernel.fail = "libceph"
        with self.assertRaises(ValueError):
            self.load(["krb5", "krb5enc", "libceph", "rbd"])
        denied = runtime.state_report(self.state, self.kernel)
        self.assertEqual(denied["journal"]["modules"]["libceph"]["error"], "denied")
        self.assertEqual(denied["journal"]["modules"]["libceph"]["status"], 1)
        self.assertEqual(denied["journal"]["modules"]["libceph"]["phase"], "absent")
        self.assertEqual(denied["recorded_boot"], "boot-one")
        self.assertEqual(denied["current_boot"], "boot-one")
        self.assertEqual(denied["current_baseline"], self.kernel.baseline())
        self.kernel.fail = None
        self.load(["krb5", "krb5enc", "libceph", "rbd"])
        retried = runtime.state_report(self.state, self.kernel)
        self.assertEqual(retried["journal"]["attempts"][:3], denied["journal"]["attempts"])
        self.assertEqual(retried["journal"]["baseline"], denied["journal"]["baseline"])

    def test_status_distinguishes_interrupted_intent_and_a_new_boot(self):
        self.kernel.interrupted = True
        with self.assertRaises(ValueError):
            self.load(["dm_delay"])
        report = runtime.state_report(self.state, self.kernel)
        self.assertEqual(report["journal"]["modules"]["dm_delay"]["phase"], "intent")
        self.assertNotIn("status", report["journal"]["modules"]["dm_delay"])
        self.kernel.boot_id = "boot-two"
        report = runtime.state_report(self.state, self.kernel, True)
        self.assertEqual(report["recorded_boot"], "boot-one")
        self.assertEqual(report["current_boot"], "boot-two")

    def test_interrupted_intent_blocks_blind_retry(self):
        self.kernel.interrupted = True
        with self.assertRaisesRegex(ValueError, "load interrupted"):
            self.load(["krb5"])
        self.kernel.interrupted = False
        with self.assertRaisesRegex(ValueError, "unreconciled"):
            self.load(["krb5"])
        self.assertTrue(runtime.state_report(self.state, self.kernel)["restart_required"])

    def test_old_boot_record_needs_restart_verification(self):
        self.load(["dm_delay"])
        with self.assertRaisesRegex(ValueError, "restart has not cleared"):
            runtime.state_report(self.state, self.kernel, True)
        self.kernel.boot_id = "boot-two"
        with self.assertRaisesRegex(ValueError, "restart has not cleared"):
            runtime.state_report(self.state, self.kernel, True)
        self.kernel.modules.clear()
        self.assertTrue(runtime.state_report(self.state, self.kernel, True)["restart_verified"])
        with self.assertRaisesRegex(ValueError, "old-boot"):
            self.load(["dm_delay"])

    def test_nonzero_syscall_with_residency_cannot_be_silently_accepted(self):
        def resident_error(path):
            self.kernel.modules.add(path.stem)
            return 1, "uncertain"
        self.kernel.load = resident_error
        with self.assertRaisesRegex(ValueError, "load failed"):
            self.load(["dm_delay"])
        self.assertTrue(runtime.state_report(self.state, self.kernel)["restart_required"])
        with self.assertRaisesRegex(ValueError, "unverified provenance"):
            self.load(["dm_delay"])

    def test_mismatch_stops_before_state_or_syscall(self):
        self.kernel.admit = lambda _: (_ for _ in ()).throw(ValueError("engine input mismatch"))
        with self.assertRaisesRegex(ValueError, "input mismatch"):
            self.load(["dm_delay"])
        self.assertEqual(self.kernel.calls, [])
        self.assertFalse((self.state / "state.json").exists())


class ArtifactTest(unittest.TestCase):
    """Substitute ELF-tool observations explicitly to test manifest admission."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "dm_delay.ko").write_bytes(b"ELF substitute")
        (self.root / "SOURCES.txt").write_text("source")
        fingerprint = {"architecture": "aarch64", "release": PILOT["release"]}
        self.manifest = {"schema_version": 1, "pilot": PILOT, "set": "dm-delay", "fingerprint": fingerprint,
                         "input_revision": hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:16],
                         "build": {"source_commit": "d6779423febce846dfd3503b42cbf2cfabf2f7fe", "toolchain": "checked",
                                   "config_delta": ["DM_DELAY"], "kernel_symvers": "hash", "base_btf": "hash",
                                   "header_count": 1, "checked_kernel_imports": {"checked": ["module_layout"]}},
                         "modules": [{"name": "dm_delay", "path": "dm_delay.ko", "sha256": runtime.sha(self.root / "dm_delay.ko"),
                                      "vermagic": PILOT["release"] + " SMP", "depends": [], "imports": {"module_layout": "0x1234"}}]}
        def elf(*args):
            if args[0] == "modinfo":
                return {"name": "dm_delay", "vermagic": PILOT["release"] + " SMP", "depends": ""}[args[2]]
            if args[0] == "objdump":
                return "0 .BTF 0\n1 .BTF.base 0"
            if args[0] == "modprobe":
                return "0x1234 module_layout"
            return "present"
        mock = patch.object(runtime, "command", side_effect=elf)
        mock.start()
        self.addCleanup(mock.stop)

    def validate(self):
        (self.root / "manifest.json").write_text(json.dumps(self.manifest))
        return runtime.validate(self.root)

    def test_valid_contract_and_corruption(self):
        self.assertEqual(self.validate()["set"], "dm-delay")
        (self.root / "dm_delay.ko").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.validate()

    def test_traversal_duplicate_names_and_dependency_drift(self):
        original = copy.deepcopy(self.manifest)
        for change in (lambda m: m["modules"][0].update(path="../dm_delay.ko"),
                       lambda m: m["modules"].append(copy.deepcopy(m["modules"][0])),
                       lambda m: m["modules"][0].update(depends=["unknown"])):
            self.manifest = copy.deepcopy(original)
            change(self.manifest)
            with self.assertRaises(ValueError):
                self.validate()

    def test_unknown_schema_missing_metadata_and_extra_payload_refused(self):
        self.manifest["schema_version"] = 2
        with self.assertRaisesRegex(ValueError, "unknown manifest"):
            self.validate()
        self.manifest["schema_version"] = 1
        del self.manifest["build"]["kernel_symvers"]
        with self.assertRaisesRegex(ValueError, "missing build evidence"):
            self.validate()
        self.manifest["build"]["kernel_symvers"] = "hash"
        (self.root / "rbd.ko").write_text("unexpected")
        with self.assertRaisesRegex(ValueError, "unexpected or missing"):
            self.validate()


if __name__ == "__main__":
    unittest.main()
