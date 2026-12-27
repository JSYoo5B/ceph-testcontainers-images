"""The MGR module requirement probe of check-runtime.sh, run on module trees."""
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
import venv

from unittest import mock
from check import role_check
from check import mgr_modules
from roles import extract

ALWAYS_ON = ('balancer', 'crash', 'devicehealth', 'orchestrator', 'pg_autoscaler', 'progress',
             'rbd_support', 'status', 'telemetry', 'volumes')


def probe_source():
    return Path(mgr_modules.__file__).read_text()


def build_record(result, modules):
    """The source cannot-run record the role build makes of this probe's
    output, as if check-runtime.sh had run it in a source image."""
    stdout = result.stdout + "COMPLETE\tmgr-modules\n"
    with tempfile.TemporaryDirectory() as folder, mock.patch.object(extract.subprocess, "run") as run:
        run.return_value = subprocess.CompletedProcess([], result.returncode, stdout, "")
        return extract.probe_source_mgr_modules("source@sha256:pinned", "linux/amd64", list(modules),
                                              Path(folder) / "source-mgr-modules.log")


def write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))


# What the MGR needs to load a module: a package that binds a MgrModule subclass.
MODULE_CLASS = "\nfrom mgr_module import MgrModule as _MgrModule\nclass Module(_MgrModule):\n    pass\n"


def package(root, name, body):
    """A requested module: its module.py body, then the class the MGR loads."""
    write(root / name / "__init__.py", "from .module import Module\n")
    write(root / name / "module.py", textwrap.dedent(body) + MODULE_CLASS)


def module_tree(root):
    """A release-shaped module path: the shared files and the baseline modules."""
    write(root / "mgr_module.py", """
        import os
        import ceph_module
        from mgr_util import helper
        class MgrModule:
            pass
        """)
    write(root / "mgr_util.py", """
        import os
        if 'UNITTEST' in os.environ:
            import tests
        def helper():
            pass
        """)
    for name in set(ALWAYS_ON) | {"mirroring", "snap_schedule"}:
        write(root / name / "__init__.py", "from .module import Module\n")
        write(root / name / "module.py", """
            import json
            from mgr_module import MgrModule
            from typing import TYPE_CHECKING
            if TYPE_CHECKING:
                import only_for_type_checkers
            try:
                import optional_accelerator
            except ImportError:
                optional_accelerator = None
            class Module(MgrModule):
                pass
            """)
        # A module's own test suite is not part of its runtime closure.
        write(root / name / "tests" / "test_module.py", "import pytest_only_in_tests\n")


def version_package(root):
    # A minimal installed-parser stand-in for source call-graph tests;
    # native checks use the source image's real pkg_resources implementation.
    write(root / "packaging" / "__init__.py", "")
    write(root / "packaging" / "version.py", """
        class Version:
            def __init__(self, text):
                self.release = tuple(int(part) for part in text.split('.'))
                self.epoch = 0
                self.pre = self.post = self.dev = self.local = None
            def __lt__(self, other):
                width = max(len(self.release), len(other.release))
                return self.release + (0,)*(width-len(self.release)) < other.release + (0,)*(width-len(other.release))
            def __le__(self, other):
                return not other < self
        def parse(text):
            return Version(text)
        """)


class MGRModuleProbeTests(unittest.TestCase):
    def test_source_and_built_images_receive_the_imported_analyzer(self):
        self.assertIs(extract.runtime_script, role_check.runtime_script)
        script = role_check.runtime_script()
        self.assertEqual(script.count(probe_source()), 1)
        subprocess.run(["sh", "-n"], input=script, text=True, check=True)

    def run_probe(self, root, release="20.2.4", requested=(), python=sys.executable, source=None):
        result = subprocess.run([python, "-", str(root), release, *requested], input=source or probe_source(),
                                capture_output=True, text=True, timeout=120)
        checks = {}
        kinds = {}
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if fields[0] == "CHECK":
                checks[fields[2]] = fields[1]
            elif fields[0] == "FAILURE":
                kinds[fields[2]] = fields[1]
        return result, checks, kinds

    def test_the_baseline_is_the_always_on_list_plus_the_four_fixture_modules(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            result, checks, _ = self.run_probe(root)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            expected = set(ALWAYS_ON) | {"volumes", "rbd_support", "mirroring", "snap_schedule"}
            self.assertEqual({name.split(":", 1)[1] for name in checks if name.startswith("mgr-module:")}, expected)
            self.assertTrue(all(status == "passed" for status in checks.values()), checks)
            for release in ("19.2.5", "21.2.0"):
                self.assertEqual(self.run_probe(root, release)[0].returncode, 0)

    def test_quincy_and_reef_baseline_matches_each_stable_patch(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            quincy = [f"17.2.{p}" for p in range(9)]
            reef = [f"18.2.{p}" for p in (0, 1, 2, 4, 5, 6, 7, 8)]
            for release in quincy + reef:
                with self.subTest(release=release):
                    self.assertCountEqual(mgr_modules.ALWAYS_ON[release], ALWAYS_ON)
                    result, checks, _ = self.run_probe(root, release)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual({key.split(":", 1)[1] for key in checks if key.startswith("mgr-module:")},
                                     set(ALWAYS_ON) | {"mirroring", "snap_schedule"})

    def version_probe(self, body):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            version_package(root)
            package(root, "tc_version", body)
            return self.run_probe(root, requested=["tc_version"])

    def test_quincy_dashboard_strict_version_guards(self):
        # Analyze the source without requiring distutils on the test host.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "backports.py"
            for version, expected in (("18.4.0", False), ("3.6", True), ("3.7.0", False),
                                      ("3.5.0", True), ("3.6.1.2", None), ("3.6rc1", None)):
                with self.subTest(version=version), mock.patch.object(mgr_modules, "root", root, create=True):
                    write(path, f"""
                        from distutils.version import StrictVersion
                        def patch(v):
                            if StrictVersion("3.5.0") <= v < StrictVersion("3.7.0"):
                                import missing_legacy_server
                            if v < "9.0.0":
                                import plain_text_dependency
                        patch("{version}")
                        """)
                    proof = mgr_modules.VersionProof()
                    guard, plain = proof.trees[path].body[1].body
                    self.assertIs(proof.gate(path, guard), expected)
                    self.assertIsNone(proof.gate(path, plain))

    def test_package_version_compatibility_imports_follow_proven_inputs(self):
        result, checks, _ = self.version_probe("""
            from packaging.version import parse
            def legacy(v):
                if parse('3.5.0') <= v < parse('3.7.0'):
                    import tc_missing_old_server
            def adapter(v):
                if v < parse('9.0.0'):
                    import tc_missing_legacy_ssl
                else:
                    import ssl
            def modern(v):
                if v < parse('10.2.0'):
                    adapter(v)
                legacy(v)
            def setup(text):
                version = parse(text)
                modern(version)
            setup('18.6.1')
            """)
        self.assertEqual((result.returncode, checks['mgr-module-load:tc_version'], checks['mgr-module-run:tc_version']),
                         (0, 'passed', 'passed'), result.stdout + result.stderr)
        # Activating either legacy branch still requires its missing import.
        for version in ('3.6.0', '8.0.0'):
            result, checks, _ = self.version_probe("""
                from packaging.version import parse
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_active_dependency
                compatibility(parse('%s'))
                """ % version)
            self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
            self.assertIn('tc_missing_active_dependency', result.stdout)

    def test_later_callbacks_cannot_reuse_import_time_version_observations(self):
        cases = {
            'derived local': """
                def setup(text):
                    version = parse(text)
                    if version < parse('9.0.0'):
                        import tc_missing_callback_dependency
                setup('18.6.1')
                def later():
                    setup('3.6.0')
                """,
            'class callback': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_callback_dependency
                compatibility(parse('18.6.1'))
                class Callback:
                    def later(self):
                        compatibility(parse('3.6.0'))
                """,
            'alias': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_callback_dependency
                compatibility(parse('18.6.1'))
                saved = compatibility
                def later():
                    saved(parse('3.6.0'))
                """,
        }
        for name, body in cases.items():
            with self.subTest(name):
                result, checks, _ = self.version_probe('from packaging.version import parse\n' + textwrap.dedent(body))
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
                self.assertIn('tc_missing_callback_dependency', result.stdout)

    def test_cross_file_callbacks_constrain_imported_helpers(self):
        cases = {
            'class callback': "class Callback:\n    def later(self):\n        compatibility(parse('3.6.0'))",
            'lambda': "later = lambda: compatibility(parse('3.6.0'))",
            'imported alias': "saved = compatibility\ndef later():\n    saved(parse('3.6.0'))",
            'function attribute': "saved = compatibility.__call__\ndef later():\n    saved(parse('3.6.0'))",
            'module alias': "from . import helper\nsaved = helper\ndef later():\n    saved.compatibility(parse('3.6.0'))",
            'module namespace': "from . import helper\nsaved = helper.__dict__\ndef later():\n    saved['compatibility'](parse('3.6.0'))",
            'star import': "from .helper import *\ndef later():\n    compatibility(parse('3.6.0'))",
        }
        for name, callback in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, 'tc_version', "from packaging.version import parse\nfrom .helper import compatibility\n"
                        + "compatibility(parse('18.6.1'))\n" + callback + '\n')
                write(root / 'tc_version/helper.py', """
                    from packaging.version import parse
                    def compatibility(v):
                        if v < parse('9.0.0'):
                            import tc_missing_callback_dependency
                    """)
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
                self.assertIn('tc_missing_callback_dependency', result.stdout)

    def assert_callback_missing_dependency(self, root, dependency):
        # Independently exercise the callback which a completed package load
        # does not call. A passing closure would conceal this runtime failure.
        program = ("import sys, types\n"
                   "sys.modules['ceph_module'] = types.ModuleType('ceph_module')\n"
                   "sys.path.insert(0, sys.argv[1])\n"
                   "from tc_version import module\n"
                   "module.later()\n")
        actual = subprocess.run([sys.executable, '-I', '-B', '-c', program, str(root)],
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(actual.returncode, 0)
        self.assertIn('ModuleNotFoundError', actual.stderr)
        self.assertIn(dependency, actual.stderr)

    def test_non_store_rebinding_invalidates_parameter_and_local_version_facts(self):
        cases = {
            'parameter import': "def compatibility(v):\n    from .values import low as v\n    if v < parse('9.0.0'):\n        import tc_missing_rebound_dependency\ndef later():\n    compatibility(parse('18.6.1'))",
            'local import': "def later():\n    v = parse('18.6.1')\n    from .values import low as v\n    if v < parse('9.0.0'):\n        import tc_missing_rebound_dependency",
            'function definition': "def low_function(fn):\n    return parse('3.6.0')\ndef compatibility(v):\n    @low_function\n    def v():\n        pass\n    if v < parse('9.0.0'):\n        import tc_missing_rebound_dependency\ndef later():\n    compatibility(parse('18.6.1'))",
            'async definition': "def low_function(fn):\n    return parse('3.6.0')\ndef compatibility(v):\n    @low_function\n    async def v():\n        pass\n    if v < parse('9.0.0'):\n        import tc_missing_rebound_dependency\ndef later():\n    compatibility(parse('18.6.1'))",
            'class definition': "class LowType(type):\n    def __lt__(self, other):\n        return True\ndef compatibility(v):\n    class v(metaclass=LowType):\n        pass\n    if v < parse('9.0.0'):\n        import tc_missing_rebound_dependency\ndef later():\n    compatibility(parse('18.6.1'))",
        }
        if sys.version_info >= (3, 10):
            cases.update({
                'parameter sequence capture': "def compatibility(v):\n    match [parse('3.6.0')]:\n        case [v]:\n            if v < parse('9.0.0'):\n                import tc_missing_rebound_dependency\ndef later():\n    compatibility(parse('18.6.1'))",
                'local sequence capture': "def later():\n    v = parse('18.6.1')\n    match [parse('3.6.0')]:\n        case [v]:\n            if v < parse('9.0.0'):\n                import tc_missing_rebound_dependency",
                'as capture': "def later():\n    v = parse('18.6.1')\n    match parse('3.6.0'):\n        case _ as v:\n            if v < parse('9.0.0'):\n                import tc_missing_rebound_dependency",
            })
        for name, body in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, 'tc_version', 'from packaging.version import parse\n' + body + '\n')
                write(root / 'tc_version/values.py', "from packaging.version import parse\nlow = parse('3.6.0')\n")
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                                 (1, 'failed'), result.stdout + result.stderr)
                self.assertIn('tc_missing_rebound_dependency', result.stdout)
                self.assert_callback_missing_dependency(root, 'tc_missing_rebound_dependency')

    def test_definition_header_rebinding_invalidates_enclosing_parser(self):
        headers = (
            "def header(value=(parse := low)):\n    pass",
            "async def header(value=(parse := low)):\n    pass",
            "header = lambda value=(parse := low): None",
            "class Header((parse := low) and object):\n    pass",
            "@(parse := low)\ndef header():\n    pass",
        )
        for header in headers:
            with self.subTest(header), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, 'tc_version', "from packaging.version import parse, Version\n"
                        + "def low(text):\n    return Version('3.6.0')\n" + header
                        + "\ndef later():\n    if parse('18.6.1') < Version('9.0.0'):\n"
                        + "        import tc_missing_header_dependency\n")
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                                 (1, 'failed'), result.stdout + result.stderr)
                self.assertIn('tc_missing_header_dependency', result.stdout)
                self.assert_callback_missing_dependency(root, 'tc_missing_header_dependency')

    def test_nested_definition_headers_rebind_enclosing_local_parser(self):
        headers = (
            "def header(value=(parse := low)):\n    pass",
            "async def header(value=(parse := low)):\n    pass",
            "header = lambda value=(parse := low): None",
            "class Header((parse := low) and object):\n    pass",
            "@(parse := low)\ndef header():\n    pass",
        )
        cases = [(header, False) for header in headers]
        # A nested body's local name must not leak out to the caller scope.
        cases.extend((
            ("def header():\n    parse = low", True),
            ("def header(parse):\n    pass", True),
            ("header = lambda parse: None", True),
            ("class Header:\n    parse = low", True),
        ))
        for header, passed in cases:
            with self.subTest(header), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, 'tc_version', "from packaging.version import parse, Version\n"
                        + "def low(text):\n    return Version('3.6.0')\ndef later():\n"
                        + textwrap.indent(header, '    ')
                        + "\n    if parse('18.6.1') < Version('9.0.0'):\n"
                        + "        import tc_missing_nested_header_dependency\n")
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                                 (0, 'passed') if passed else (1, 'failed'), result.stdout + result.stderr)
                if not passed:
                    self.assertIn('tc_missing_nested_header_dependency', result.stdout)
                    self.assert_callback_missing_dependency(root, 'tc_missing_nested_header_dependency')

    def test_exception_target_rebinding_keeps_unknown_fallback_dependencies(self):
        result, checks, _ = self.version_probe("""
            from packaging.version import parse
            def compatibility(v):
                try:
                    import tc_missing_trigger
                except Exception as v:
                    if v < parse('9.0.0'):
                        import tc_missing_exception_dependency
            def later():
                compatibility(parse('18.6.1'))
            """)
        # The caught exception is not the incoming Version. Its value is
        # deliberately not evaluated: unknown fallback imports stay required.
        self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                         (1, 'failed'), result.stdout + result.stderr)
        self.assertIn('tc_missing_exception_dependency', result.stdout)

    @unittest.skipIf(sys.version_info < (3, 10), 'pattern bindings require Python 3.10')
    def test_pattern_star_and_mapping_rest_bind_unknown_values(self):
        for pattern, subject in (('[*v]', "[parse('3.6.0')]"), ('{**v}', "{'low': parse('3.6.0')}")):
            with self.subTest(pattern):
                result, checks, _ = self.version_probe("from packaging.version import parse\ndef later():\n"
                    + "    v = parse('18.6.1')\n    match " + subject + ":\n        case " + pattern + ":\n"
                    + "            if v < parse('9.0.0'):\n                import tc_missing_unknown_pattern_dependency\n")
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                                 (1, 'failed'), result.stdout + result.stderr)
                self.assertIn('tc_missing_unknown_pattern_dependency', result.stdout)

    @unittest.skipIf(sys.version_info < (3, 10), 'pattern bindings require Python 3.10')
    def test_module_pattern_binding_shadows_parser_and_exports_names(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            version_package(root)
            package(root, 'tc_version', """
                from packaging.version import parse, Version
                from .values import low_parser
                match low_parser:
                    case parse:
                        pass
                def later():
                    if parse('18.6.1') < Version('9.0.0'):
                        import tc_missing_shadowed_pattern_dependency
                """)
            write(root / 'tc_version/values.py', """
                from packaging.version import parse
                def low_parser(text):
                    return parse('3.6.0')
                match parse('3.6.0'):
                    case exported:
                        pass
                """)
            result, checks, _ = self.run_probe(root, requested=['tc_version'])
            self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                             (1, 'failed'), result.stdout + result.stderr)
            self.assertIn('tc_missing_shadowed_pattern_dependency', result.stdout)
            self.assert_callback_missing_dependency(root, 'tc_missing_shadowed_pattern_dependency')
            # The same capture is also an exported name for the independent
            # import-closure inventory; it must not look like a missing symbol.
            package(root, 'tc_version', 'from .values import exported\n')
            result, checks, _ = self.run_probe(root, requested=['tc_version'])
            self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                             (0, 'passed'), result.stdout + result.stderr)

    def test_scoped_imports_invalidate_imported_helper_proofs(self):
        cases = {
            'direct member': "from .helper import compatibility\ncompatibility(parse('3.6.0'))",
            'aliased member': "from .helper import compatibility as saved\nsaved(parse('3.6.0'))",
            'relative module': "from . import helper\nhelper.compatibility(parse('3.6.0'))",
            'absolute module alias': "import tc_version.helper as helper\nhelper.compatibility(parse('3.6.0'))",
            'absolute package binding': "import tc_version.helper\ntc_version.helper.compatibility(parse('3.6.0'))",
            'reexport': "from .export import compatibility\ncompatibility(parse('3.6.0'))",
            'nested callback': "def nested():\n    from .helper import compatibility\n    compatibility(parse('3.6.0'))\nnested()",
            'method callback': "class Callback:\n    def run(self):\n        from . import helper\n        helper.compatibility(parse('3.6.0'))\nCallback().run()",
        }
        for name, body in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, 'tc_version', "from packaging.version import parse\nfrom .helper import compatibility\n"
                        + "compatibility(parse('18.6.1'))\ndef later():\n" + textwrap.indent(body, '    ') + '\n')
                write(root / 'tc_version/helper.py', """
                    from packaging.version import parse
                    def compatibility(v):
                        if v < parse('9.0.0'):
                            import tc_missing_scoped_dependency
                    """)
                write(root / 'tc_version/export.py', 'from .helper import compatibility\n')
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                                 (1, 'failed'), result.stdout + result.stderr)
                self.assertIn('tc_missing_scoped_dependency', result.stdout)
                self.assert_callback_missing_dependency(root, 'tc_missing_scoped_dependency')

    def test_scoped_import_of_an_unrelated_export_does_not_expose_all_helpers(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            version_package(root)
            package(root, 'tc_version', """
                from packaging.version import parse
                from .helper import compatibility
                compatibility(parse('18.6.1'))
                def later():
                    from .helper import unrelated
                    compatibility(parse('18.6.1'))
                """)
            write(root / 'tc_version/helper.py', """
                from packaging.version import parse
                unrelated = object()
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_unrelated_dependency
                """)
            result, checks, _ = self.run_probe(root, requested=['tc_version'])
            self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                             (0, 'passed'), result.stdout + result.stderr)

    def test_variadic_callees_cannot_hide_mutation_of_version_arguments(self):
        cases = {
            'positional': ("def mutate(*values):\n    values[0].release = (3, 6, 0)", 'mutate(v)'),
            'keyword': ("def mutate(**values):\n    values['version'].release = (3, 6, 0)", 'mutate(version=v)'),
            'positional tail': ("def mutate(ignored, *values):\n    values[0].release = (3, 6, 0)", 'mutate(None, v)'),
            'keyword tail': ("def mutate(ignored, **values):\n    values['version'].release = (3, 6, 0)", 'mutate(None, version=v)'),
            'both kinds': ("def mutate(*values, **named):\n    named['version'].release = (3, 6, 0)", 'mutate(None, version=v)'),
            'indirect': ("def mutate(*values):\n    values[0].release = (3, 6, 0)\ndef relay(value):\n    mutate(value)", 'relay(v)'),
        }
        for name, (mutator, call) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, 'tc_version', textwrap.dedent("""
                    from packaging.version import parse
                    def compatibility(v):
                        if v < parse('9.0.0'):
                            import tc_missing_variadic_dependency
                    """) + '\n' + mutator + "\ndef later():\n    v = parse('18.6.1')\n    " + call
                        + '\n    compatibility(v)\n')
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                                 (1, 'failed'), result.stdout + result.stderr)
                self.assertIn('tc_missing_variadic_dependency', result.stdout)
                self.assert_callback_missing_dependency(root, 'tc_missing_variadic_dependency')

    def test_aliases_mutation_and_shadowing_cannot_preserve_version_facts(self):
        cases = {
            'object alias': "v = parse('18.6.1')\nother = v\nother.release = (3, 6, 0)\ncompatibility(v)",
            'unknown mutator': "v = parse('18.6.1')\nunknown(v)\ncompatibility(v)",
            'direct mutator': "v = parse('18.6.1')\nmutate(v)\ncompatibility(v)",
            'indirect mutator': "v = parse('18.6.1')\nforward(v)\ncompatibility(v)",
            'method': "v = parse('18.6.1')\nv.change()\ncompatibility(v)",
            'lambda callback': "compatibility(parse('18.6.1'))\nlater = lambda: compatibility(parse('3.6.0'))",
            'nested callback': "compatibility(parse('18.6.1'))\ndef later():\n    def nested():\n        compatibility(parse('3.6.0'))",
            'exception parser binding': "try:\n    pass\nexcept Exception as parse:\n    compatibility(parse('18.6.1'))",
            'local parser import': "from other_parser import parse\ncompatibility(parse('18.6.1'))",
            'local parser argument': "compatibility(parse('18.6.1'))",
            'function attribute escape': "compatibility(parse('18.6.1'))\nlater = compatibility.__call__",
            'namespace lookup': "compatibility(parse('18.6.1'))\nlater = globals()['compatibility']",
            'helper callback argument': "compatibility(parse('18.6.1'))\nconsume(compatibility)",
            'default input': "compatibility()",
            'recursive input': "compatibility(v)",
        }
        prefix = """
            from packaging.version import parse
            def compatibility(v=None):
                if v < parse('9.0.0'):
                    import tc_missing_guarded_dependency
            def mutate(v):
                v.release = (3, 6, 0)
            def forward(v):
                mutate(v)
        """
        for name, body in cases.items():
            with self.subTest(name):
                # An unexecuted callback must still have its dependencies.
                arg = 'parse' if name == 'local parser argument' else 'v'
                result, checks, _ = self.version_probe(textwrap.dedent(prefix) + '\ndef later(%s):\n' % arg
                                                       + textwrap.indent(body, '    ') + '\n')
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
                self.assertIn('tc_missing_guarded_dependency', result.stdout)

    def test_cross_file_direct_import_aliases_carry_proven_inputs(self):
        for imported, call in (("from .helper import compatibility as compat", "compat"),
                               ("from . import helper", "helper.compatibility"),
                               ("import tc_version.helper as helper", "helper.compatibility")):
            with self.subTest(imported), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, 'tc_version', "from packaging.version import parse\n" + imported
                        + "\n" + call + "(parse('18.6.1'))\n")
                write(root / 'tc_version/helper.py', """
                    from packaging.version import parse
                    def compatibility(v):
                        if v < parse('9.0.0'):
                            import tc_missing_guarded_dependency
                    """)
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (0, 'passed'), result.stdout)

    def test_installed_package_version_is_an_isolated_fact_with_bounded_uses(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            environment = folder / 'environment'
            venv.EnvBuilder(with_pip=False).create(environment)
            python = str(environment / 'bin/python')
            site = Path(subprocess.check_output([python, '-c', "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True).strip())
            write(site / 'tc_installed_version.py', "__version__ = '18.6.1'\n")
            root = folder / 'mgr'
            module_tree(root)
            version_package(root)
            helper = """
                from packaging.version import parse
                def setup(text):
                    version = parse(text)
                    if version < parse('9.0.0'):
                        import tc_missing_installed_dependency
                """
            cases = {
                'direct': ("import tc_installed_version as pkg\nsetup(pkg.__version__)", True),
                'optional fallback': ("try:\n    import tc_installed_version as pkg\nexcept ImportError:\n    pkg = None\nif pkg is not None:\n    setup(pkg.__version__)", True),
                'unguarded fallback': ("try:\n    import tc_installed_version as pkg\nexcept ImportError:\n    pkg = None\nsetup(pkg.__version__)", False),
                'optional mutated': ("try:\n    import tc_installed_version as pkg\nexcept ImportError:\n    pkg = None\nif pkg is not None:\n    def later():\n        pkg.__version__ = '3.6.0'\n    setup(pkg.__version__)", False),
                'package alias escape': ("import tc_installed_version as pkg\nother = pkg\nsetup(pkg.__version__)", False),
                'reflective escape': ("import tc_installed_version as pkg\nother = pkg.__dict__\nsetup(pkg.__version__)", False),
                'foreign mutation': ("import tc_installed_version as pkg\nsetup(pkg.__version__)", False),
                'foreign local mutation': ("import tc_installed_version as pkg\nsetup(pkg.__version__)", False),
            }
            for name, (body, passed) in cases.items():
                with self.subTest(name):
                    mutation = root / 'tc_version/other.py'
                    mutation.unlink(missing_ok=True)
                    if name == 'foreign mutation':
                        write(mutation, "import tc_installed_version as cp\ndef later():\n    cp.__version__ = '3.6.0'\n")
                    elif name == 'foreign local mutation':
                        write(mutation, "def later():\n    import tc_installed_version as cp\n    cp.__version__ = '3.6.0'\n")
                    package(root, 'tc_version', textwrap.dedent(helper) + body + '\n')
                    result, checks, _ = self.run_probe(root, requested=['tc_version'], python=python)
                    self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']),
                                     (0, 'passed') if passed else (1, 'failed'), result.stdout + result.stderr)
                    if not passed:
                        self.assertIn('tc_missing_installed_dependency', result.stdout)
            mutation.unlink(missing_ok=True)
            # Probe failures cannot supply a default version. The actual module
            # load remains successful; only the independent installed-fact
            # subprocess is made inconclusive here.
            package(root, 'tc_version', textwrap.dedent(helper) + cases['direct'][0] + '\n')
            program = 'json.dump(getattr(importlib.import_module(sys.argv[2]),"__version__",None),channel)'
            for replacement in ('channel.write("not json")', 'os._exit(0)', 'os._exit(3)',
                                '__import__("time").sleep(2)'):
                with self.subTest(replacement):
                    source = probe_source().replace(program, replacement).replace('timeout=10, pass_fds=', 'timeout=0.1, pass_fds=')
                    result, checks, _ = self.run_probe(root, requested=['tc_version'], python=python, source=source)
                    self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
                    self.assertIn('tc_missing_installed_dependency', result.stdout)

    def test_unknown_mixed_or_modified_version_inputs_keep_both_branches(self):
        cases = {
            'never observed': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                """,
            'unknown caller': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                def future(value):
                    compatibility(v=value)
                compatibility(parse('18.6.1'))
                """,
            'mixed observations': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                compatibility(parse('18.6.1'))
                try:
                    compatibility(parse('3.6.0'))
                except ImportError:
                    pass
                """,
            'unknown after known': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                compatibility(parse('18.6.1'))
                try:
                    compatibility(None)
                except TypeError:
                    pass
                """,
            'unknown module-level argument': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                version = parse('18.6.1')
                compatibility(version)
                """,
            'starred caller': """
                def compatibility(v):
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                compatibility(*[parse('18.6.1')])
                """,
            'mutated item': """
                def compatibility(v):
                    if False:
                        v[0] = 1
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                compatibility(parse('18.6.1'))
                """,
            'mutated attribute': """
                def compatibility(v):
                    v.release = (18, 6, 1)
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                compatibility(parse('18.6.1'))
                """,
            'shadowed parser': """
                def compatibility(v, parse):
                    if v < parse('9.0.0'):
                        import tc_missing_unknown_dependency
                compatibility(Version('18.6.1'), Version)
                """,
        }
        for name, body in cases.items():
            with self.subTest(name):
                result, checks, _ = self.version_probe('from packaging.version import parse, Version\n' + textwrap.dedent(body))
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
                self.assertIn('tc_missing_unknown_dependency', result.stdout)

    def test_unknown_loop_inputs_cannot_specialize_an_imported_helper(self):
        for arguments in ("parse('18.6.1'), None", "None, parse('18.6.1')", "parse('18.6.1'), parse('3.6.0')"):
            with self.subTest(arguments), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                module_tree(root)
                version_package(root)
                package(root, "tc_version", """
                    from packaging.version import parse
                    from . import helper
                    for version in (%s):
                        try:
                            helper.compatibility(version)
                        except (TypeError, ImportError):
                            pass
                    """ % arguments)
                write(root / 'tc_version' / 'helper.py', """
                    from packaging.version import parse
                    def compatibility(v):
                        if v < parse('9.0.0'):
                            import tc_missing_unknown_dependency
                    """)
                result, checks, _ = self.run_probe(root, requested=['tc_version'])
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
                self.assertIn('tc_missing_unknown_dependency', result.stdout)

    def test_non_plain_versions_do_not_prune_imports(self):
        for field, value in (('local', "'vendor'"), ('pre', "('rc', 1)"), ('post', '1'), ('dev', '1'), ('epoch', '1')):
            with self.subTest(field):
                result, checks, _ = self.version_probe("""
                    from packaging.version import parse
                    def compatibility(v):
                        if v < parse('9.0.0'):
                            import tc_missing_non_plain_dependency
                    value = parse('18.6.1')
                    value.%s = %s
                    compatibility(value)
                    """ % (field, value))
                self.assertEqual((result.returncode, checks['mgr-module-load:tc_version']), (1, 'failed'), result.stdout)
                self.assertIn('tc_missing_non_plain_dependency', result.stdout)

    def test_a_missing_baseline_module_is_a_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            (root / "snap_schedule" / "module.py").unlink()
            result, checks, kinds = self.run_probe(root)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(checks["mgr-module:snap_schedule"], "failed")
            self.assertEqual(kinds["mgr-module:snap_schedule"], "missing_file")
            self.assertEqual(checks["mgr-module:volumes"], "passed")

    def test_an_unrecorded_release_or_module_path_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            for release in ("17.2.9", "18.2.3", "18.2.9", "22.2.0"):
                result, checks, kinds = self.run_probe(root, release)
                self.assertEqual((result.returncode, checks["mgr-baseline-list"]), (1, "failed"))
                self.assertIn(release, result.stdout)
            result, checks, kinds = self.run_probe(root / "absent")
            self.assertEqual((result.returncode, kinds["mgr-module-path"]), (1, "missing_file"))

    def test_a_consumer_module_of_any_valid_name_is_checked_with_its_closure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            package(root, "tc_consumer", """
                import json
                import tc_shared_helper
                from mgr_module import MgrModule
                from . import local_part
                """)
            write(root / "tc_consumer" / "local_part.py", "import hashlib\n")
            write(root / "tc_shared_helper.py", "import sqlite3\n")
            result, checks, _ = self.run_probe(root, requested=["tc_consumer"])
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual((checks["mgr-module:tc_consumer"], checks["mgr-module-load:tc_consumer"]),
                             ("passed", "passed"))

    def test_a_missing_dependency_is_attributed_to_its_module(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            write(root / "tc_broken" / "module.py", "import tc_shared_helper\n")
            # The missing package is a dependency of a shared internal file.
            write(root / "tc_shared_helper.py", "def f():\n    import tc_absent_dependency_package\n")
            result, checks, kinds = self.run_probe(root, requested=["tc_broken", "absent_module"])
            self.assertEqual(result.returncode, 1)
            self.assertEqual(checks["mgr-module:tc_broken"], "passed")
            self.assertEqual(kinds["mgr-module-load:tc_broken"], "loading_failure")
            self.assertIn("MGR module tc_broken dependency tc_absent_dependency_package: ModuleNotFoundError",
                          result.stdout)
            self.assertEqual(kinds["mgr-module:absent_module"], "missing_file")
            # The failure stays with the requested module; the baseline passes.
            self.assertEqual(checks["mgr-module-load:volumes"], "passed")
            parsed, _ = role_check.parse_probe(result.stdout + "VERSION\tceph-mgr\tceph version 20.2.4 (abc) tentacle\n")
            failed = {item["name"]: item["failure_kind"] for item in parsed if item["status"] != "passed"}
            self.assertEqual(failed, {"mgr-module-load:tc_broken": "loading_failure",
                                      "mgr-module:absent_module": "missing_file"})

    def dotted_probe(self, root, body):
        package(root, "tc_dotted", body)
        result, checks, kinds = self.run_probe(root, requested=["tc_dotted"])
        return result, checks["mgr-module-load:tc_dotted"]

    def test_a_dotted_import_needs_its_submodule_not_only_the_parent_package(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            # Positive controls: present submodules of a present package.
            result, status = self.dotted_probe(root, """
                import email.mime.text
                import xml.etree.ElementTree as ElementTree
                import os.path
                """)
            self.assertEqual((result.returncode, status), (0, "passed"), result.stdout)
            # The parent package email exists; its submodule does not.
            result, status = self.dotted_probe(root, "import email.tc_missing_submodule\n")
            self.assertEqual((result.returncode, status), (1, "failed"))
            self.assertIn("MGR module tc_dotted dependency email.tc_missing_submodule: ModuleNotFoundError",
                          result.stdout)

    def test_a_from_import_needs_its_module_path_and_each_name(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            # Positive controls: an attribute, a submodule that is not yet an
            # attribute of its package, a dotted module path, a star import,
            # a built-in module's attribute and the embedded MGR module.
            result, status = self.dotted_probe(root, """
                from json import dumps
                from email import mime
                from email.mime import text
                from email.mime.text import MIMEText
                from os.path import *
                from sys import argv
                from ceph_module import BaseMgrModule
                """)
            self.assertEqual((result.returncode, status), (0, "passed"), result.stdout)
            for body, shown in (
                    # A missing submodule in the dotted module path.
                    ("from email.tc_missing_submodule import anything\n",
                     "from email.tc_missing_submodule import anything: ModuleNotFoundError"),
                    # A present module without that attribute or submodule.
                    ("from email import tc_missing_name\n",
                     "from email import tc_missing_name: ImportError"),
                    ("from email.mime.text import tc_missing_name\n",
                     "from email.mime.text import tc_missing_name: ImportError"),
                    ("from sys import tc_missing_name\n",
                     "from sys import tc_missing_name: ImportError")):
                result, status = self.dotted_probe(root, body)
                self.assertEqual((result.returncode, status), (1, "failed"), body)
                self.assertIn("MGR module tc_dotted dependency " + shown, result.stdout)

    def test_a_python_version_branch_not_taken_is_not_required(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            # The shapes of the release modules (mgr_util, smb): the branch
            # for another Python version imports names this one lacks.
            result, status = self.dotted_probe(root, """
                import sys
                from sys import version_info
                if sys.version_info >= (3, 3):
                    from threading import Timer
                else:
                    from threading import _Timer as Timer
                if sys.version_info < (3, 0):
                    from tc_absent_python2 import name
                if version_info >= (99, 0):
                    from typing import tc_absent_future_name
                elif sys.version_info >= (3, 0):
                    import json
                """)
            self.assertEqual((result.returncode, status), (0, "passed"), result.stdout)
            # The branch this interpreter takes stays required.
            result, status = self.dotted_probe(root, """
                import sys
                if sys.version_info >= (3, 0):
                    from threading import tc_absent_name
                else:
                    import json
                """)
            self.assertEqual((result.returncode, status), (1, "failed"))
            self.assertIn("from threading import tc_absent_name", result.stdout)

    def test_a_dotted_internal_import_needs_its_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            write(root / "tc_internal" / "__init__.py")
            write(root / "tc_internal" / "part.py", "import json\n")
            write(root / "tc_internal" / "sub" / "__init__.py", "anything = None\n")
            result, status = self.dotted_probe(root, """
                import tc_internal.part
                from tc_internal.sub import anything
                from mgr_util import helper
                """)
            self.assertEqual((result.returncode, status), (0, "passed"), result.stdout)
            result, status = self.dotted_probe(root, "from tc_internal.tc_missing import anything\n")
            self.assertEqual((result.returncode, status), (1, "failed"))
            self.assertIn("MGR module tc_dotted dependency from tc_internal.tc_missing import anything: "
                          "internal module tc_internal.tc_missing not found", result.stdout)
            result, status = self.dotted_probe(root, "import mgr_util.tc_missing\n")
            self.assertEqual((result.returncode, status), (1, "failed"))
            # A present internal module without the imported name.
            for body in ("from mgr_util import tc_missing_name\n", "from tc_internal.sub import tc_missing_name\n",
                         "from tc_internal import tc_missing_name\n"):
                result, status = self.dotted_probe(root, body)
                self.assertEqual((result.returncode, status), (1, "failed"), body)
                self.assertIn(".tc_missing_name not found", result.stdout)

    def test_environment_gated_hooks_and_import_fallbacks_are_optional(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            package(root, "tc_hooks", """
                import os
                if 'COVERAGE_ENABLED' in os.environ:
                    import tc_absent_coverage
                if 'UNITTEST' not in os.environ:
                    import json
                else:
                    from tc_absent_tests import mock
                if os.environ.get('TC_DEBUG'):
                    import tc_absent_debugger
                from os import environ
                if 'SNAP_SCHED_UNITTEST' in environ:
                    import tc_absent_tests
                elif 'UNITTEST' in environ:
                    import tc_absent_tests
                try:
                    import queue
                except ImportError:
                    import tc_absent_python2_queue
                """)
            result, checks, _ = self.run_probe(root, requested=["tc_hooks"])
            self.assertEqual(result.returncode, 0, result.stdout)
            # The required branch of a negated environment test stays required.
            package(root, "tc_hooks", """
                import os
                if 'UNITTEST' not in os.environ:
                    import tc_absent_runtime_dependency
                """)
            result, checks, _ = self.run_probe(root, requested=["tc_hooks"])
            self.assertEqual(checks["mgr-module-load:tc_hooks"], "failed")

    def test_an_import_fallback_needs_one_branch_that_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            for body in (
                    # An optional accelerator without another required import.
                    "try:\n    import tc_fast\nexcept ImportError:\n    tc_fast = None\n",
                    "try:\n    import tc_fast\nexcept ImportError:\n    pass\n",
                    "try:\n    import tc_fast\nexcept ModuleNotFoundError:\n    tc_fast = None\n",
                    "try:\n    import tc_fast\nexcept Exception:\n    tc_fast = None\n",
                    "try:\n    import tc_fast\nexcept:\n    tc_fast = None\n",
                    # Either branch of a fallback may be the one that loads.
                    "try:\n    import tc_missing_first\nexcept ImportError:\n    import json\n",
                    "try:\n    import json\nexcept ImportError:\n    import tc_missing_fallback\n",
                    # The first handler that catches the failure runs.
                    "try:\n    import tc_missing\nexcept KeyError:\n    import tc_never\n"
                    "except (AttributeError, ImportError):\n    import json\n",
                    # A nested fallback that loads satisfies the outer try.
                    "try:\n    try:\n        import tc_a\n    except ImportError:\n        import json\n"
                    "except ImportError:\n    import tc_c\n",
                    # else runs only after the body loaded.
                    "try:\n    import tc_missing\nexcept ImportError:\n    tc_missing = None\n"
                    "else:\n    import tc_never_run\n",
                    # A version branch not taken inside a fallback.
                    "import sys\ntry:\n    if sys.version_info < (3, 0):\n        import tc_python2\n"
                    "    else:\n        import json\nexcept ImportError:\n    import tc_never\n"):
                result, status = self.dotted_probe(root, body)
                self.assertEqual((result.returncode, status), (0, "passed"), body + result.stdout)
            for body, shown in (
                    # Neither branch of the fallback loads.
                    ("try:\n    import tc_missing_first\nexcept ImportError:\n    import tc_missing_fallback\n",
                     ("tc_missing_first: ModuleNotFoundError", "tc_missing_fallback: ModuleNotFoundError")),
                    # The handler that runs fails, though a later one would load.
                    ("try:\n    import tc_missing\nexcept ModuleNotFoundError:\n    import tc_missing_fallback\n"
                     "except ImportError:\n    import json\n", ("tc_missing_fallback: ModuleNotFoundError",)),
                    # Nested fallbacks that all fail.
                    ("try:\n    try:\n        import tc_a\n    except ImportError:\n        import tc_b\n"
                     "except ImportError:\n    import tc_c\n", ("tc_c: ModuleNotFoundError",)),
                    # else runs after the body loaded; finally always runs.
                    ("try:\n    import json\nexcept ImportError:\n    json = None\nelse:\n    import tc_missing_after\n",
                     ("tc_missing_after: ModuleNotFoundError",)),
                    ("try:\n    import tc_fast\nexcept ImportError:\n    tc_fast = None\n"
                     "finally:\n    import tc_missing_final\n", ("tc_missing_final: ModuleNotFoundError",)),
                    # A handler that does not catch the failure.
                    ("try:\n    import tc_missing\nexcept KeyError:\n    pass\n", ("tc_missing: ModuleNotFoundError",)),
                    ("try:\n    from json import tc_missing_name\nexcept ModuleNotFoundError:\n    tc_missing_name = None\n",
                     ("from json import tc_missing_name: ImportError",)),
                    # The version branch taken inside a fallback stays one branch.
                    ("import sys\ntry:\n    if sys.version_info >= (3, 0):\n        import tc_missing_a\n"
                     "    else:\n        import json\nexcept ImportError:\n    import tc_missing_b\n",
                     ("tc_missing_a: ModuleNotFoundError", "tc_missing_b: ModuleNotFoundError"))):
                result, status = self.dotted_probe(root, body)
                self.assertEqual((result.returncode, status), (1, "failed"), body + result.stdout)
                for line in shown:
                    self.assertIn("MGR module tc_dotted dependency " + line, result.stdout, body)

    def test_a_handler_that_cannot_complete_does_not_recover_the_import(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            for body in (
                    # A genuine optional fallback completes, so the import is recovered.
                    "import logging\ntry:\n    import tc_fast\nexcept ImportError:\n"
                    "    logging.warning('no tc_fast')\n    tc_fast = None\n",
                    # A conditional raise: one path through the handler completes.
                    "import os\ntry:\n    import tc_fast\nexcept ImportError:\n"
                    "    if os.getpid() == 0:\n        raise\n    tc_fast = None\n",
                    "import os\ntry:\n    import tc_fast\nexcept ImportError as e:\n"
                    "    if os.getpid() == 0:\n        raise RuntimeError('x') from e\n    else:\n        tc_fast = None\n",
                    # A raise in a nested function does not run when the handler does.
                    "try:\n    import tc_fast\nexcept ImportError:\n    def fail():\n        raise\n",
                    # A handler that catches its own raise completes.
                    "try:\n    import tc_fast\nexcept ImportError:\n    try:\n        raise KeyError()\n"
                    "    except KeyError:\n        tc_fast = None\n",
                    # contextlib.suppress swallows the raise.
                    "import contextlib\ntry:\n    import tc_fast\nexcept ImportError:\n"
                    "    with contextlib.suppress(RuntimeError):\n        raise RuntimeError('x')\n",
                    # The raise in a branch for another Python version is never taken.
                    "import sys\ntry:\n    import tc_fast\nexcept ImportError:\n"
                    "    if sys.version_info < (3, 0):\n        raise\n    tc_fast = None\n",
                    # An outer handler recovers what an inner one re-raises.
                    "try:\n    try:\n        import tc_fast\n    except ImportError:\n        raise\n"
                    "except ImportError:\n    tc_fast = None\n",
                    "try:\n    try:\n        import tc_fast\n    except ImportError as e:\n"
                    "        raise ImportError('wrapped') from e\nexcept ImportError:\n    tc_fast = None\n"):
                result, status = self.dotted_probe(root, body)
                self.assertEqual((result.returncode, status), (0, "passed"), body + result.stdout)
            missing = "MGR module tc_dotted dependency tc_missing_first: ModuleNotFoundError"
            for body, shown in (
                    # A bare re-raise propagates the failed import.
                    ("try:\n    import tc_missing_first\nexcept ImportError:\n    raise\n",
                     "tc_dotted/module.py:3: the handler re-raises"),
                    # Also after logging.
                    ("import logging\ntry:\n    import tc_missing_first\nexcept ImportError:\n"
                     "    logging.error('tc_missing_first is required')\n    raise\n",
                     "tc_dotted/module.py:4: the handler re-raises"),
                    # Re-raising the bound exception.
                    ("try:\n    import tc_missing_first\nexcept ImportError as e:\n    raise e\n",
                     "tc_dotted/module.py:3: the handler re-raises"),
                    # A different exception, with or without a cause.
                    ("try:\n    import tc_missing_first\nexcept ImportError:\n    raise RuntimeError('required')\n",
                     "tc_dotted/module.py:3: the handler raises RuntimeError"),
                    ("try:\n    import tc_missing_first\nexcept ImportError as e:\n"
                     "    raise RuntimeError('required') from e\n",
                     "tc_dotted/module.py:3: the handler raises RuntimeError"),
                    # Every branch of the handler raises.
                    ("import os\ntry:\n    import tc_missing_first\nexcept ImportError:\n"
                     "    if os.getpid():\n        raise\n    else:\n        raise KeyError()\n",
                     "tc_dotted/module.py:4: the handler re-raises"),
                    # Other unconditional exits.
                    ("import sys\ntry:\n    import tc_missing_first\nexcept ImportError:\n    sys.exit(1)\n",
                     "tc_dotted/module.py:4: the handler raises SystemExit"),
                    ("import os\ntry:\n    import tc_missing_first\nexcept ImportError:\n    os._exit(1)\n",
                     "tc_dotted/module.py:4: the handler raises SystemExit"),
                    ("try:\n    import tc_missing_first\nexcept ImportError:\n    assert False, 'required'\n",
                     "tc_dotted/module.py:3: the handler raises AssertionError"),
                    # A re-raised ImportError is still caught by an outer ImportError
                    # handler, but RuntimeError is not.
                    ("try:\n    try:\n        import tc_missing_first\n    except ImportError as e:\n"
                     "        raise RuntimeError('x') from e\nexcept ImportError:\n    tc_missing_first = None\n",
                     "tc_dotted/module.py:4: the handler raises RuntimeError")):
                result, status = self.dotted_probe(root, body)
                self.assertEqual((result.returncode, status), (1, "failed"), body + result.stdout)
                self.assertIn(missing, result.stdout, body)
                self.assertIn("MGR module tc_dotted dependency " + shown, result.stdout, body)

    def relative_probe(self, root, body):
        write(root / "tc_rel" / "module.py", body + MODULE_CLASS)
        result, checks, kinds = self.run_probe(root, requested=["tc_rel"])
        return result, checks["mgr-module-load:tc_rel"]

    def test_an_explicit_relative_import_needs_its_target(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            write(root / "tc_rel" / "__init__.py", "from .module import Module\n")
            write(root / "tc_rel" / "helper.py", "import json\ndef read():\n    pass\n")
            write(root / "tc_rel" / "sub" / "__init__.py", "from .. import helper\nVALUE = 1\n")
            write(root / "tc_rel" / "sub" / "leaf.py", "from ..helper import read\n")
            # Positive controls: a sibling module and its name, the package's
            # submodules, a name of a subpackage and a parent-relative import.
            result, status = self.relative_probe(root, """\
                from .helper import read
                from . import helper, sub
                from .sub import VALUE, leaf
                from .sub.leaf import read as leaf_read
                """.replace("                ", ""))
            self.assertEqual((result.returncode, status), (0, "passed"), result.stdout)
            for body, shown in (
                    ("from .missing_helper import read\n",
                     "from .missing_helper import read: internal module tc_rel.missing_helper not found"),
                    ("from . import missing_helper\n",
                     "from . import missing_helper: internal name tc_rel.missing_helper not found"),
                    ("from .helper import tc_missing_name\n",
                     "from .helper import tc_missing_name: internal name tc_rel.helper.tc_missing_name not found"),
                    ("from .sub.missing import x\n",
                     "from .sub.missing import x: internal module tc_rel.sub.missing not found"),
                    ("from ..pkg import y\n",
                     "from ..pkg import y: relative import beyond the top-level package")):
                result, status = self.relative_probe(root, body)
                self.assertEqual((result.returncode, status), (1, "failed"), body + result.stdout)
                self.assertIn("MGR module tc_rel dependency " + shown, result.stdout, body)
            # A module outside a package has no parent for a relative import.
            write(root / "tc_shared_relative.py", "from . import anything\n")
            result, status = self.relative_probe(root, "import tc_shared_relative\n")
            self.assertEqual((result.returncode, status), (1, "failed"))
            self.assertIn("from . import anything: relative import with no parent package", result.stdout)

    # Dependencies print banners and warnings on import, on both streams and
    # below Python's buffers, including lines in the shape of a result record
    # and bytes that are not UTF-8.
    NOISE = textwrap.dedent("""
        import os, sys
        print("banner of %s" % __name__)
        print("%s\\tImportError\\tforged by the import" % __name__)
        print("warning from %s" % __name__, file=sys.stderr)
        sys.stdout.flush()
        sys.stderr.flush()
        os.write(1, b"unbuffered stdout\\n")
        os.write(2, b"unbuffered stderr\\n")
        os.write(1, b"raw stdout \\xff\\n")
        os.write(2, b"raw stderr of %s \\xff\\n" % __name__.encode())
        """)

    def noisy_probe(self, folder, body):
        """Run the probe with noisy packages in a real site-packages, as the
        clean interpreter of the probe sees them."""
        root = Path(folder) / "mgr"
        module_tree(root)
        env = Path(folder) / "env"
        venv.create(env, with_pip=False)
        python = str(env / "bin" / "python")
        site = Path(subprocess.run([python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                                   capture_output=True, text=True, check=True).stdout.strip())
        write(site / "tc_noisy_ok" / "__init__.py", self.NOISE + "def ready():\n    pass\n")
        write(site / "tc_noisy_broken" / "__init__.py", self.NOISE + "import tc_absent_noisy_dependency\n")
        write(site / "tc_noisy_exit" / "__init__.py", self.NOISE + "os._exit(0)\n")
        write(site / "tc_noisy_crash" / "__init__.py", self.NOISE + "os._exit(3)\n")
        # An exception message with an undecodable file name, as the import
        # system builds it from bytes that are not UTF-8.
        write(site / "tc_noisy_undecodable" / "__init__.py", self.NOISE +
              "raise ImportError('cannot open ' + b'lib\\xff.so'.decode('utf-8', 'surrogateescape'))\n")
        package(root, "tc_noisy", body)
        return self.run_probe(root, requested=["tc_noisy"], python=python)

    def test_a_noisy_import_that_loads_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            result, checks, _ = self.noisy_probe(folder, """
                import this
                import tc_noisy_ok
                from tc_noisy_ok import ready
                """)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(checks["mgr-module-load:tc_noisy"], "passed")
            self.assertNotIn("banner of", result.stdout)
            self.assertNotIn("raw st", result.stdout)

    def test_a_noisy_import_that_fails_is_reported_as_it_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            result, checks, kinds = self.noisy_probe(folder, """
                import tc_noisy_ok
                import tc_noisy_broken
                import tc_noisy_undecodable
                """)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(kinds["mgr-module-load:tc_noisy"], "loading_failure")
            self.assertIn("MGR module tc_noisy dependency tc_noisy_broken: ModuleNotFoundError: "
                          "No module named 'tc_absent_noisy_dependency'", result.stdout)
            self.assertIn("MGR module tc_noisy dependency tc_noisy_undecodable: ImportError: "
                          "cannot open lib\\udcff.so", result.stdout)
            # The noisy dependency that loads is not reported, forged or not.
            self.assertNotIn("dependency tc_noisy_ok", result.stdout)
            self.assertNotIn("forged by the import", result.stdout)
            self.assertEqual(checks["mgr-module-load:volumes"], "passed")

    def test_a_probe_that_ends_without_its_result_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            # The import ends the probe with status 0 before it writes a result.
            result, checks, kinds = self.noisy_probe(folder, "import tc_noisy_exit\n")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(kinds["mgr-module-load:tc_noisy"], "loading_failure")
            self.assertIn("dependency probe exited 0 without a result: warning from tc_noisy_exit", result.stdout)
            self.assertIn("raw stderr of tc_noisy_exit \\xff", result.stdout)

    def test_a_probe_that_crashes_reports_its_undecodable_diagnostic(self):
        with tempfile.TemporaryDirectory() as folder:
            result, checks, kinds = self.noisy_probe(folder, "import tc_noisy_crash\n")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(kinds["mgr-module-load:tc_noisy"], "loading_failure")
            self.assertIn("dependency probe exited 3: warning from tc_noisy_crash", result.stdout)
            self.assertIn("raw stderr of tc_noisy_crash \\xff", result.stdout)
            # The crash is reported on the module that needs the dependency.
            self.assertEqual(checks["mgr-module-load:volumes"], "failed")

    def test_selected_module_assets_and_invalid_names(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            package(root, "dashboard", "import json\n")
            result, checks, kinds = self.run_probe(root, requested=["dashboard"])
            self.assertEqual(kinds["mgr-module-assets:dashboard"], "missing_file")
            write(root / "dashboard" / "frontend" / "dist" / "index.html", "<html></html>\n")
            result, checks, _ = self.run_probe(root, requested=["dashboard"])
            self.assertEqual((result.returncode, checks["mgr-module-assets:dashboard"]), (0, "passed"))
            # The baseline alone never asks for dashboard assets.
            self.assertNotIn("mgr-module-assets:dashboard", self.run_probe(root)[1])
            result, checks, _ = self.run_probe(root, requested=["../etc"])
            self.assertEqual((result.returncode, checks["mgr-module-names"]), (1, "failed"))

    # The release influx module: its client import is optional, so the import
    # closure loads, and can_run() reports the missing client.
    INFLUX = """
        from typing import Tuple
        try:
            from influxdb import InfluxDBClient
        except ImportError:
            InfluxDBClient = None
        from mgr_module import MgrModule
        class Module(MgrModule):
            @staticmethod
            def can_run() -> Tuple[bool, str]:
                if InfluxDBClient is not None:
                    return True, ""
                else:
                    return False, "influxdb python module not found"
        """

    def test_a_module_that_cannot_run_fails_with_its_own_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            write(root / "influx" / "__init__.py", "from .module import Module\n")
            write(root / "influx" / "module.py", self.INFLUX)
            result, checks, kinds = self.run_probe(root, requested=["influx"])
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(checks["mgr-module-load:influx"], "passed")
            self.assertEqual((checks["mgr-module-run:influx"], kinds["mgr-module-run:influx"]),
                             ("failed", "loading_failure"))
            self.assertIn("MGR module influx cannot run: influxdb python module not found", result.stdout)
            self.assertEqual(checks["mgr-module-run:volumes"], "passed")
            # The role build records this refusal, and only it.
            self.assertEqual(build_record(result, ["influx", "volumes"]),
                             {"influx": "influxdb python module not found"})
            # The same tree runs once the client is importable.
            write(root / "influxdb.py", "class InfluxDBClient:\n    pass\n")
            result, checks, _ = self.run_probe(root, requested=["influx"])
            self.assertEqual((result.returncode, checks["mgr-module-run:influx"]), (0, "passed"), result.stdout)
            # The probe imports modules without writing bytecode into the image.
            self.assertEqual(list(root.rglob("__pycache__")), [])

    def test_a_module_runs_only_as_the_mgr_loads_it(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            # The MGR loads the first MgrModule subclass the package binds;
            # the embedded module's names exist only as empty classes.
            write(root / "tc_order" / "__init__.py", "from .module import First, Second\n")
            write(root / "tc_order" / "module.py", """
                import ceph_module
                from mgr_module import MgrModule
                NATIVE = ceph_module.BasePyOSDMap
                class First(MgrModule):
                    @classmethod
                    def can_run(cls):
                        return False, "first class refuses"
                class Second(MgrModule):
                    pass
                """)
            # A package that binds no MgrModule subclass is not a module.
            write(root / "tc_no_class" / "__init__.py", "")
            write(root / "tc_no_class" / "module.py", "import json\n")
            # Errors at import time and in can_run() are the module's failure.
            package(root, "tc_raises", "raise RuntimeError('cannot start here')\n")
            write(root / "tc_can_run_raises" / "__init__.py", "from .module import Module\n")
            write(root / "tc_can_run_raises" / "module.py", """
                from mgr_module import MgrModule
                class Module(MgrModule):
                    @staticmethod
                    def can_run():
                        raise KeyError('mgr/tc/option')
                """)
            result, checks, kinds = self.run_probe(
                root, requested=["tc_order", "tc_no_class", "tc_raises", "tc_can_run_raises"])
            self.assertEqual(result.returncode, 1)
            # Only can_run() returning false is the module's refusal; an error
            # or a package without a module class is a load failure.
            for name, reason, said in (("tc_order", "first class refuses", "cannot run"),
                                       ("tc_no_class", "no MgrModule subclass in package tc_no_class", "failed to load"),
                                       ("tc_raises", "RuntimeError: cannot start here", "failed to load"),
                                       ("tc_can_run_raises", "KeyError: 'mgr/tc/option'", "failed to load")):
                self.assertEqual((checks["mgr-module-load:" + name], checks["mgr-module-run:" + name],
                                  kinds["mgr-module-run:" + name]), ("passed", "failed", "loading_failure"), name)
                self.assertIn("MGR module %s %s: %s" % (name, said, reason), result.stdout)
                self.assertEqual(result.stdout.count("MGR module %s " % name), 1, name)
            # A module whose import closure fails is reported once, by that check.
            package(root, "tc_broken", "import tc_absent_dependency_package\n")
            result, checks, _ = self.run_probe(root, requested=["tc_broken"])
            self.assertEqual(checks["mgr-module-load:tc_broken"], "failed")
            self.assertNotIn("mgr-module-run:tc_broken", checks)
            # The role build records only the refusal; a load failure fails it.
            for name in ("tc_no_class", "tc_raises", "tc_can_run_raises"):
                alone, _, _ = self.run_probe(root, requested=[name])
                with self.subTest(name), self.assertRaisesRegex(extract.BuildError, "beyond modules that refuse"):
                    build_record(alone, [name])
            alone, _, _ = self.run_probe(root, requested=["tc_order"])
            self.assertEqual(build_record(alone, ["tc_order"]), {"tc_order": "first class refuses"})

    def test_a_load_that_does_not_complete_is_inconclusive(self):
        """A load that times out, exits abnormally or is killed, or that leaves
        no valid report for its own module, says nothing about the module: it
        fails the check as the checker's failure, never as the module's
        refusal."""
        report = "import json, os, sys\nos.write(int(sys.argv[1]), %r)\nos._exit(0)\n"
        shapes = {
            "tc_exits": ("import os\nos._exit(3)\n", "checker_failure", "exited 3"),
            "tc_killed": ("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n", "checker_failure", "exited -9"),
            "tc_interrupted": ("raise KeyboardInterrupt\n", "checker_failure", "exited -2"),
            "tc_silent": ("import os\nos._exit(0)\n", "checker_failure", "no valid report"),
            "tc_malformed": (report % b'{"module": "tc_malformed", "outc', "checker_failure", "no valid report"),
            "tc_not_object": (report % b'["refuses"]', "checker_failure", "no valid report"),
            "tc_foreign": (report % b'{"module": "influx", "outcome": "refuses", "reason": "x"}',
                           "checker_failure", "not this module"),
            "tc_unknown": (report % b'{"module": "tc_unknown", "outcome": "maybe", "reason": "x"}',
                           "checker_failure", "invalid outcome"),
            "tc_bad_versions": (report % b'{"module": "tc_bad_versions", "outcome": "refuses", "reason": "x", "versions": {"../foreign.py": {}}}',
                                 "checker_failure", "no valid report"),
            "tc_no_reason": (report % b'{"module": "tc_no_reason", "outcome": "refuses", "reason": ""}',
                             "checker_failure", "invalid outcome"),
            "tc_slow": ("import time\ntime.sleep(30)\n", "timeout", "took more than 2 seconds"),
        }
        source = probe_source()
        self.assertEqual(source.count("RUN_TIMEOUT = 120\n"), 1)
        source = source.replace("RUN_TIMEOUT = 120\n", "RUN_TIMEOUT = 2\n")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            for name, (body, _, _) in shapes.items():
                package(root, name, body)
            result, checks, kinds = self.run_probe(root, requested=sorted(shapes), source=source)
            self.assertEqual(result.returncode, 1)
            for name, (_, kind, shown) in shapes.items():
                self.assertEqual((checks["mgr-module-load:" + name], checks["mgr-module-run:" + name],
                                  kinds["mgr-module-run:" + name]), ("passed", "failed", kind), name)
                line = next(line for line in result.stdout.splitlines() if line.startswith("MGR module %s " % name))
                self.assertTrue(line.startswith("MGR module %s run probe was inconclusive: " % name), line)
                self.assertIn(shown, line, name)
            self.assertNotIn("cannot run", result.stdout)
            self.assertEqual(checks["mgr-module-run:volumes"], "passed")
            # The role build records none of them as unable to run: each one
            # alone makes the source probe inconclusive.
            for name in shapes:
                alone, _, _ = self.run_probe(root, requested=[name], source=source)
                with self.subTest(name), self.assertRaisesRegex(extract.BuildError, "inconclusive for mgr-module-run:"):
                    build_record(alone, [name, "volumes"])

    def test_a_reason_cannot_forge_a_report_line(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module_tree(root)
            write(root / "tc_forger" / "__init__.py", "from .module import Module\n")
            write(root / "tc_forger" / "module.py", """
                from mgr_module import MgrModule
                class Module(MgrModule):
                    @staticmethod
                    def can_run():
                        return False, "x\\nMGR module influx cannot run: y\\nCHECK\\tfailed\\tmgr-module-run:influx"
                """)
            result, checks, _ = self.run_probe(root, requested=["tc_forger"])
            self.assertIn("MGR module tc_forger cannot run: x\\nMGR module influx", result.stdout)
            self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("MGR module")],
                             [next(line for line in result.stdout.splitlines() if "tc_forger cannot run" in line)])
            self.assertNotIn("mgr-module-run:influx", checks)


if __name__ == "__main__":
    unittest.main()
