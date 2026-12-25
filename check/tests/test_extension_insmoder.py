"""insmoder runtime and admission. The kernel is a small explicit fake: these
tests show the helper's decisions and journal, never native insertion."""
import contextlib
import hashlib
import io
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE.parent))
import extension_check
import extension_runtime

spec = importlib.util.spec_from_file_location("insmoder", HERE / "insmoder" / "insmoder.py")
insmoder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(insmoder)

RELEASE = "7.0.14-linuxkit"


def elf(machine=183, kind=1, body=b""):
    return b"\x7fELF\x02\x01\x01" + b"\x00" * 9 + kind.to_bytes(2, "little") + machine.to_bytes(2, "little") + body


class FakeHost:
    """The kernel's answers, set per test. insert() records each call and
    applies the result the test scripted for that module."""

    def __init__(self, resident=(), results=None, depends=None, boot="boot-a"):
        self.present = set(resident)
        self.results = results or {}
        self.depends = depends or {}
        self.booted = boot
        self.inserted = []
        self.allowed = {"initial_user_namespace": True, "cap_sys_module": True, "modules_enabled": True}

    def release(self):
        return RELEASE

    def machine(self):
        return "aarch64"

    def boot(self):
        return self.booted

    def resident(self, name):
        return name in self.present

    def modules(self):
        return sorted(self.present)

    def taint(self):
        return "0"

    def modinfo(self, path):
        name = path.name[:-3]
        return {"name": name, "vermagic": RELEASE + " SMP preempt mod_unload aarch64",
                "depends": ",".join(self.depends.get(name, ()))}

    def insert(self, path):
        name = path.name[:-3]
        self.inserted.append(name)
        result = self.results.get(name, (0, ""))
        if isinstance(result, BaseException):
            raise result
        status, error = result
        if status == 0:
            self.present.add(name)
        return status, error

    def module_unload(self):
        return "n"

    def prerequisites(self):
        return dict(self.allowed)


class Workspace:
    def __init__(self, directory):
        self.input = Path(directory) / "input"
        self.state = Path(directory) / "state"
        self.input.mkdir()
        self.state.mkdir()

    def plan(self, *names, provenance=None, files=None):
        modules = []
        for name in names:
            payload = (files or {}).get(name, elf(body=name.encode()))
            (self.input / (name + ".ko")).write_bytes(payload)
            modules.append({"name": name, "file": name + ".ko", "sha256": hashlib.sha256(payload).hexdigest()})
        plan = {"contract": 1, "modules": modules}
        if provenance is not None:
            plan["provenance"] = provenance
        (self.input / "modules.json").write_text(json.dumps(plan))
        return plan

    def run(self, host, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = insmoder.main(list(argv), host=host, input_root=str(self.input), state=str(self.state))
        return code, json.loads(out.getvalue())

    def journal(self):
        return json.loads((self.state / "journal.json").read_text())


class InputTests(unittest.TestCase):
    def refused(self, mutate, kind="invalid_input"):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5", "krb5enc")
            mutate(work)
            host = FakeHost()
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"], output["kind"]), (2, "refused", kind), output)
            self.assertEqual(host.inserted, [])
            self.assertFalse((work.state / "journal.json").exists())

    def test_input_that_differs_from_its_plan_is_refused_before_any_insertion(self):
        cases = {
            "changed file": lambda w: (w.input / "krb5.ko").write_bytes(elf(body=b"other")),
            "extra file": lambda w: (w.input / "extra.ko").write_bytes(elf()),
            "missing file": lambda w: (w.input / "krb5enc.ko").unlink(),
            "symlink": lambda w: ((w.input / "krb5enc.ko").unlink(), (w.input / "krb5enc.ko").symlink_to("krb5.ko")),
            "path in file name": lambda w: (w.input / "modules.json").write_text(json.dumps(
                {"contract": 1, "modules": [{"name": "krb5", "file": "../krb5.ko", "sha256": "0" * 64}]})),
            "repeated name": lambda w: (w.input / "modules.json").write_text(json.dumps(
                {"contract": 1, "modules": [json.loads((w.input / "modules.json").read_text())["modules"][0]] * 2})),
            "other contract": lambda w: (w.input / "modules.json").write_text(json.dumps({"contract": 2, "modules": []})),
            "unknown field": lambda w: (w.input / "modules.json").write_text(json.dumps(
                dict(json.loads((w.input / "modules.json").read_text()), catalog="x"))),
            "no plan": lambda w: (w.input / "modules.json").unlink(),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                self.refused(mutate)

    def test_wrong_machine_kernel_or_dependency_order_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5", files={"krb5": elf(machine=62)})
            code, output = work.run(FakeHost(), "check")
            self.assertEqual((code, output["kind"]), (2, "incompatible_input"))
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5")
            host = FakeHost()
            host.modinfo = lambda path: {"name": "krb5", "vermagic": "6.8.0 SMP", "depends": ""}
            code, output = work.run(host, "check")
            self.assertEqual((code, output["kind"]), (2, "incompatible_input"))
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            # libceph needs krb5, which the plan lists only after it.
            work.plan("libceph", "krb5")
            code, output = work.run(FakeHost(depends={"libceph": ["krb5"]}), "check")
            self.assertEqual((code, output["kind"]), (2, "missing_dependency"))
            # A dependency that is already resident satisfies the order.
            code, output = work.run(FakeHost(resident={"krb5"}, depends={"libceph": ["krb5"]}), "check")
            self.assertEqual((code, output["result"]), (0, "checked"))

    def test_check_never_inserts_and_reports_missing_prerequisites(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("dm_delay")
            host = FakeHost()
            host.allowed["cap_sys_module"] = False
            code, output = work.run(host, "check")
            self.assertEqual((code, output["result"], output["kind"]), (2, "refused", "denied"))
            self.assertFalse(output["prerequisites"]["cap_sys_module"])
            self.assertEqual(host.inserted, [])
            self.assertFalse((work.state / "journal.json").exists())

    def test_load_needs_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("dm_delay")
            host = FakeHost()
            code, output = work.run(host, "load")
            self.assertEqual((code, output["kind"]), (2, "not_confirmed"))
            self.assertEqual(host.inserted, [])


class LoadTests(unittest.TestCase):
    def test_modules_are_inserted_in_plan_order_and_recorded_with_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5", "krb5enc", "libceph", "rbd", provenance={"built_by": "operator"})
            host = FakeHost(depends={"libceph": ["krb5"], "rbd": ["libceph"]})
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"]), (0, "complete"))
            self.assertEqual(host.inserted, ["krb5", "krb5enc", "libceph", "rbd"])
            self.assertEqual([m["outcome"] for m in output["attempt"]["modules"]], ["inserted"] * 4)
            self.assertEqual(output["attempt"]["provenance"], {"built_by": "operator"})
            self.assertEqual(output["report"]["added"], ["krb5", "krb5enc", "libceph", "rbd"])
            self.assertTrue(output["report"]["restart_required"])
            self.assertEqual(output["report"]["module_unload"], "n")
            # A repeat finds every module already owned and inserts nothing.
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"]), (0, "complete"))
            self.assertEqual(host.inserted, ["krb5", "krb5enc", "libceph", "rbd"])
            self.assertEqual({m["outcome"] for m in output["attempt"]["modules"]}, {"owned_resident"})

    def test_a_pre_existing_module_is_used_but_never_claimed(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5", "libceph")
            host = FakeHost(resident={"krb5"}, depends={"libceph": ["krb5"]})
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual(code, 0)
            self.assertEqual(host.inserted, ["libceph"])
            self.assertEqual([m["outcome"] for m in output["attempt"]["modules"]], ["already_resident", "inserted"])
            self.assertEqual(output["report"]["added"], ["libceph"])
            self.assertEqual(output["report"]["already_resident_origin"], "not established")
            self.assertIn("krb5", work.journal()["baseline"]["modules"])

    def test_denied_and_failed_insertions_and_partial_success(self):
        for result, outcome, overall in (((1, "insmod: ERROR: could not insert module: Operation not permitted"),
                                          "denied", "partial"),
                                         ((1, "insmod: ERROR: could not insert module: Invalid module format"),
                                          "failed", "partial")):
            with self.subTest(outcome), tempfile.TemporaryDirectory() as directory:
                work = Workspace(directory)
                work.plan("krb5", "krb5enc", "libceph")
                host = FakeHost(results={"krb5enc": result})
                code, output = work.run(host, "load", "--confirm-engine-kernel")
                self.assertEqual((code, output["result"]), (3, overall))
                # Loading stops at the failure; the earlier insertion stays resident.
                self.assertEqual(host.inserted, ["krb5", "krb5enc"])
                self.assertEqual([m["outcome"] for m in output["attempt"]["modules"]], ["inserted", outcome])
                self.assertIn(result[1], output["attempt"]["modules"][1]["error"])
                self.assertEqual(output["report"]["added"], ["krb5"])
                self.assertTrue(output["report"]["restart_required"])
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("dm_delay")
            code, output = work.run(FakeHost(results={"dm_delay": (1, "Unknown symbol in module")}),
                                    "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"]), (3, "failed"))
            self.assertEqual(output["report"]["added"], [])

    def test_an_interrupted_insertion_stays_uncertain_and_is_reconciled_by_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5", "krb5enc")
            host = FakeHost(results={"krb5enc": subprocess.TimeoutExpired("insmod", 60)})
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"]), (4, "uncertain"))
            self.assertEqual(work.journal()["modules"]["krb5enc"]["phase"], "intent")
            self.assertEqual(output["report"]["unresolved"], ["krb5enc"])
            self.assertIn("krb5enc", output["report"]["added"])
            # The interrupted insertion did take effect in the kernel.
            host.present.add("krb5enc")
            host.results = {}
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual(code, 0)
            self.assertEqual([m["outcome"] for m in output["attempt"]["modules"]],
                             ["owned_resident", "resident_after_interruption"])
            record = work.journal()["modules"]["krb5enc"]
            self.assertEqual((record["phase"], record["outcome"]), ("resident", "uncertain"))

    def failing_save(self, host, when):
        """save() that raises ENOSPC once when(host) holds."""
        real = insmoder.save

        def save(path, value):
            if when(host):
                raise OSError(28, "No space left on device")
            return real(path, value)
        return mock.patch.object(insmoder, "save", side_effect=save)

    def test_a_failure_after_insertion_began_is_uncertain_never_refused(self):
        # The journal write after a successful insertion fails.
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("dm_delay")
            host = FakeHost()
            with self.failing_save(host, lambda h: bool(h.inserted)):
                code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"]), (4, "uncertain"), output)
            self.assertIn("No space left", output["attempt"]["error"])
            self.assertFalse(output["journal_persisted"])
            self.assertEqual(output["report"]["added"], ["dm_delay"])
            self.assertTrue(output["report"]["resident_now"]["dm_delay"])
            # The durable record still holds the intent, so a later load reconciles it.
            self.assertEqual(work.journal()["modules"]["dm_delay"]["phase"], "intent")
        # Reading residency after insmod fails.
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("dm_delay")
            host = FakeHost()
            resident = host.resident
            host.resident = lambda name: (_ for _ in ()).throw(OSError(5, "I/O error")) if host.inserted else resident(name)
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"]), (4, "uncertain"), output)
            self.assertIn("report_error", output)
        # A later module's intent cannot be written after an earlier insertion.
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5", "krb5enc")
            host = FakeHost()
            with self.failing_save(host, lambda h: "krb5" in h.present and not h.inserted[1:]
                                   and work.journal()["modules"]["krb5"]["phase"] == "resident"):
                code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"]), (4, "uncertain"), output)
            self.assertEqual(host.inserted, ["krb5"])

    def test_a_failure_before_any_insertion_is_still_a_refusal(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("dm_delay")
            host = FakeHost()
            with self.failing_save(host, lambda h: (work.state / "journal.json").exists()):
                code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["result"], output["kind"]), (2, "refused", "helper_error"))
            self.assertEqual(host.inserted, [])

    def test_a_different_file_for_an_inserted_module_needs_a_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("dm_delay")
            host = FakeHost()
            self.assertEqual(work.run(host, "load", "--confirm-engine-kernel")[0], 0)
            work.plan("dm_delay", files={"dm_delay": elf(body=b"rebuilt")})
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["attempt"]["modules"][0]["outcome"]), (3, "refused"))
            self.assertIn("restart", output["attempt"]["modules"][0]["error"])
            self.assertEqual(host.inserted, ["dm_delay"])


class RestartTests(unittest.TestCase):
    def test_restart_is_verified_only_on_a_new_boot_without_added_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5")
            host = FakeHost()
            work.run(host, "load", "--confirm-engine-kernel")
            # Same boot: helper or file cleanup does not remove the module.
            code, output = work.run(host, "verify-restart")
            self.assertEqual((code, output["result"], output["remaining"]), (3, "restart_not_verified", ["krb5"]))
            self.assertEqual(work.run(host, "retire")[1]["result"], "restart_not_verified")
            # An earlier boot's journal blocks a new load until it is retired.
            host.booted, host.present = "boot-b", set()
            code, output = work.run(host, "load", "--confirm-engine-kernel")
            self.assertEqual((code, output["kind"]), (2, "state_conflict"))
            code, output = work.run(host, "status")
            self.assertEqual((code, output["report"]["same_boot"], output["report"]["restart_required"]),
                             (0, False, False))
            code, output = work.run(host, "retire")
            self.assertEqual((code, output["result"]), (0, "retired"))
            self.assertTrue((work.state / "retired-boot-a.json").is_file())
            self.assertEqual(work.run(host, "load", "--confirm-engine-kernel")[0], 0)

    def test_a_new_boot_that_still_has_an_added_module_is_not_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Workspace(directory)
            work.plan("krb5")
            host = FakeHost()
            work.run(host, "load", "--confirm-engine-kernel")
            host.booted = "boot-b"
            code, output = work.run(host, "verify-restart")
            self.assertEqual((code, output["remaining"]), (3, ["krb5"]))

    def test_status_without_a_journal_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            code, output = Workspace(directory).run(FakeHost(), "status")
            self.assertEqual((code, output["kind"]), (2, "state_conflict"))


class ElfTests(unittest.TestCase):
    def test_elf_header_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "m.ko"
            for payload, machine, expected in ((elf(), "aarch64", None), (elf(machine=62), "x86_64", None),
                                               (elf(machine=62), "aarch64", "machine"),
                                               (elf(kind=3), "aarch64", "relocatable"),
                                               (b"#!/bin/sh\n" + b"\0" * 20, "aarch64", "ELF")):
                path.write_bytes(payload)
                problem = insmoder.elf_problem(path, machine)
                self.assertEqual(problem is None, expected is None, problem)
                if expected:
                    self.assertIn(expected, problem)


class CheckerTests(unittest.TestCase):
    def test_payload_search_requires_a_runnable_search_and_rejects_modules(self):
        script = extension_check.EXTENSIONS["insmoder"]["probe"].read_text()
        probe = script[script.index("no_payload()"):script.index("check payload:none")]
        probe = probe.replace("python3 - / ", 'python3 - "$1" ') + '\nno_payload "$1"'
        with tempfile.TemporaryDirectory() as directory:
            def search(root, prefix=""):
                return subprocess.run(["/bin/sh", "-c", prefix + probe, "probe", str(root)],
                                      capture_output=True, text=True, timeout=10)
            self.assertNotEqual(search(directory, "PATH=/nonexistent\n").returncode, 0)
            self.assertNotEqual(search(Path(directory) / "absent").returncode, 0)
            nested = Path(directory) / "nested"
            nested.mkdir()
            self.assertEqual(search(directory).returncode, 0)
            for name in ("module.ko", "module.ko.xz"):
                module = nested / name
                module.touch()
                result = search(directory)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(str(module), result.stderr)
                module.unlink()

    def test_unreadable_subdirectory_is_logged(self):
        script = extension_check.EXTENSIONS["insmoder"]["probe"].read_text()
        source = script.split("<<'PYTHON'\n", 1)[1].split("\nPYTHON", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory) / "private"
            private.mkdir()
            import os
            scan = os.scandir

            def restricted(path):
                if path == str(private):
                    raise PermissionError("cannot read " + path)
                return scan(path)

            with mock.patch.object(os, "scandir", restricted), mock.patch.object(sys, "argv", ["-", directory]), \
                    contextlib.redirect_stderr(io.StringIO()) as log:
                exec(source, {})
            self.assertIn(str(private), log.getvalue())

    def test_published_quick_only_contract(self):
        self.assertIn("insmoder", extension_check.PUBLISHED)
        self.assertEqual(extension_check.EXTENSIONS["insmoder"]["gate"], "quick")
        for extra in (["--functional", "--target", "ceph"], ["--rate"]):
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                extension_check.arguments(["--extension", "insmoder", "--image", "helper", *extra])

    def test_probe_runs_without_privilege_input_or_state(self):
        commands = []
        output = "".join("CHECK\tpassed\t%s\n" % n for n in extension_check.QUICK_CHECKS["insmoder"])
        output += "COMPLETE\tinsmoder\n"

        def docker(*command, **kwargs):
            commands.append(command)
            return 0, ""

        image = {"image_id": "sha256:" + "1" * 64, "platform": "linux/arm64"}
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(extension_runtime, "docker", side_effect=docker), \
                mock.patch.object(subprocess, "run",
                                  return_value=mock.Mock(returncode=0, stdout=output, stderr="")), \
                mock.patch.object(extension_runtime, "remove_container", return_value={"status": "passed"}):
            extension_check.probe("insmoder", image, mock.Mock(probe_timeout=10), Path(directory))
        create = commands[0]
        self.assertIn("--network=none", create)
        self.assertIn("--cap-drop=ALL", create)
        self.assertFalse(any(x.startswith(("--privileged", "--pid", "--mount", "--volume", "--cap-add"))
                             for x in create))
        self.assertEqual(image["status"], "passed")

    def test_probe_refusal_check_rejects_a_helper_that_accepts_a_missing_plan(self):
        probe = extension_check.EXTENSIONS["insmoder"]["probe"].read_text()
        function = probe[probe.index("refuses_missing_input() {"):probe.index("check contract:refuses-missing-input")]
        for script, expected in (('echo \'{"kind": "invalid_input", "result": "refused"}\'; exit 2', 0),
                                 ('echo \'{"result": "checked"}\'; exit 0', 1),
                                 ('echo \'{"kind": "invalid_input", "result": "refused"}\'; exit 0', 1)):
            with self.subTest(script=script), tempfile.TemporaryDirectory() as directory:
                tool = Path(directory) / "insmoder"
                tool.write_text("#!/bin/sh\n" + script + "\n")
                tool.chmod(0o755)
                result = subprocess.run(["sh", "-c", function + "\nrefuses_missing_input"],
                                        env={"PATH": directory + ":/usr/bin:/bin"})
                self.assertEqual(result.returncode, expected)

    def test_the_real_helper_refuses_a_missing_plan_with_the_probe_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = insmoder.main(["check"], host=FakeHost(), input_root=directory + "/absent")
            self.assertEqual(code, 2)
            self.assertIn('"kind": "invalid_input"', out.getvalue())
            self.assertIn('"result": "refused"', out.getvalue())


if __name__ == "__main__":
    unittest.main()
