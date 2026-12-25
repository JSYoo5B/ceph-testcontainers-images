from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "image"))
import ci_plan
import extension_test
import releases
import scenario


def tests(plan):
    return [(cell["helper"], cell["architecture"], item["test"], item["release"])
            for cell in plan["helpers"] for item in cell["tests"]]


def built(plan):
    return {cell["helper"] for cell in plan["helpers"]}


def cohorts(plan):
    return [(cell["release"], cell["variant"], cell["architecture"], *cell["scenarios"]) for cell in plan["roles"]]


class ChangedTests(unittest.TestCase):
    def test_documentation_starts_nothing(self):
        self.assertEqual(ci_plan.changed(["README.md", "docs/RELEASES.md", "LICENSE", "image/extensions/netem/README.md"]),
                         {"units": [], "helpers": [], "roles": []})

    def test_a_catalogue_change_builds_nothing(self):
        plan = ci_plan.changed(["image/releases.json", "docs/RELEASES.md"])
        self.assertEqual((plan["helpers"], plan["roles"]), ([], []))
        self.assertEqual({unit["area"] for unit in plan["units"]}, set(ci_plan.UNITS))

    def test_a_helper_change_builds_that_helper_on_both_architectures(self):
        for path, helper in (("image/extensions/clock/Dockerfile", "clock"), ("image/extension_netem.py", "netem"),
                             ("image/extensions/clock-probe/Dockerfile", "clock-probe"),
                             ("image/capture_experiment.py", "capture")):
            with self.subTest(path=path):
                plan = ci_plan.changed([path])
                self.assertEqual([(cell["helper"], cell["architecture"]) for cell in plan["helpers"]],
                                 [(helper, "amd64"), (helper, "arm64")])
                self.assertEqual(plan["roles"], [])

    def test_a_shared_build_or_checker_change_checks_every_helper(self):
        for path in ("Makefile", "image/check.py", "image/extension_check.py", "image/extension_runtime.py",
                     "image/extension_test.py", ".github/workflows/helper-checks.yml"):
            with self.subTest(path=path):
                self.assertEqual(built(ci_plan.changed([path])), set(ci_plan.HELPERS))

    def test_a_role_build_change_uses_the_default_release_only(self):
        plan = ci_plan.changed(["image/roles/build.py"])
        self.assertEqual({release for release, *_ in cohorts(plan)}, {releases.DEFAULT})
        self.assertEqual({(variant, arch) for _, variant, arch in cohorts(plan)}, releases.cohorts(releases.DEFAULT))
        self.assertEqual({cell[1] for cell in cohorts(ci_plan.changed(["image/ubuntu/Dockerfile"]))}, {"ubuntu"})

    def test_no_change_starts_a_functional_test(self):
        everything = ci_plan.changed([rule[0].replace("*", "x") for rule in ci_plan.RULES])
        self.assertEqual(tests(everything), [])
        self.assertTrue(all(cell["scenarios"] == [] for cell in everything["roles"]))

    def test_an_unlisted_path_runs_every_host_test(self):
        self.assertEqual({unit["area"] for unit in ci_plan.changed(["new-file"])["units"]}, set(ci_plan.UNITS))

    def test_every_script_has_a_rule(self):
        for path in Path(ci_plan.__file__).parent.glob("*.py"):
            with self.subTest(path=path.name):
                self.assertTrue(any(ci_plan.fnmatchcase("image/" + path.name, rule[0]) for rule in ci_plan.RULES))


class RequestTests(unittest.TestCase):
    def test_a_request_runs_what_it_names(self):
        both = ("amd64", "arm64")
        for command, expected in (
                ("/ci run netem packet-faults on 18.2.0", [("netem", a, "packet-faults", "18.2.0") for a in both]),
                ("/ci run netem rate arm64", [("netem", "arm64", "rate", releases.DEFAULT)]),
                ("/ci run netem on 18.2.0 amd64", [("netem", "amd64", test, "18.2.0") for test in extension_test.TESTS["netem"]]),
                ("/ci run clock on reef", [("clock", a, "load", "18.2." + patch) for a in both for patch in "45678"]),
                ("/ci run capture check", []), ("/ci run blockio", [])):
            with self.subTest(command=command):
                plan = ci_plan.request(command)
                self.assertEqual(tests(plan), expected)
                self.assertEqual(built(plan), {command.split()[2]})
                self.assertEqual((plan["units"], plan["roles"]), ([], []))

    def test_role_and_unit_requests(self):
        for command, expected in (
                ("/ci run roles official on 20.2.6", [("20.2.6", "official", a) for a in ("amd64", "arm64")]),
                ("/ci run roles debian on 18.2.8", [("18.2.8", "debian", "amd64")]),
                ("/ci run scenario rbd-snapshot-mirror on 18.2.8 arm64", [("18.2.8", "official", "arm64", "rbd-snapshot-mirror")]),
                ("/ci run scenario rbd ubuntu amd64", [(releases.DEFAULT, "ubuntu", "amd64", "rbd")])):
            with self.subTest(command=command):
                plan = ci_plan.request(command)
                self.assertEqual(cohorts(plan), expected)
                self.assertEqual((plan["units"], plan["helpers"]), ([], []))
        self.assertEqual(ci_plan.request("/ci run unit roles")["units"], [{"area": "roles", "python": "3.9"}])

    def test_all_is_explicit_and_selects_every_available_release(self):
        self.assertEqual({release for *_, release in tests(ci_plan.request("/ci run clock on all"))},
                         set(extension_test.candidates("clock")))
        self.assertEqual({cell[0] for cell in cohorts(ci_plan.request("/ci run roles on all"))}, set(releases.RELEASES))

    def test_unknown_names_and_combinations_are_refused_with_the_choices(self):
        for command, choice in (("/ci run nothing", "netem"), ("/ci run netem jitter", "packet-faults"),
                                ("/ci run netem on 1.2.3", "18.2.0"), ("/ci run clock on 18.2.0", "18.2.4"),
                                ("/ci run roles alpine", "debian"), ("/ci run roles debian on 18.2.0", "18.2.1"),
                                ("/ci run roles debian on 18.2.8 arm64", "19.2.4"), ("/ci run scenario", "rgw-s3"),
                                ("/ci run scenario nothing", "rgw-s3"), ("/ci run unit nothing", "checker"),
                                ("/ci run capture check on 20.2.4", "traffic")):
            with self.subTest(command=command), self.assertRaises(ci_plan.Refused) as refused:
                ci_plan.request(command)
            self.assertIn(choice, str(refused.exception))
        for command in ("/ci run", "/ci run netem on", "/ci run on 18.2.0", "/ci run netem on 18.2.0 on 18.2.1",
                        "/ci run netem rate delay", "/ci run unit on 18.2.0", "/ci run blockio on 18.2.0"):
            with self.subTest(command=command), self.assertRaises(ci_plan.Refused):
                ci_plan.request(command)

    def test_a_refusal_offers_only_the_codenames_that_the_request_can_use(self):
        with self.assertRaises(ci_plan.Refused) as refused:
            ci_plan.request("/ci run roles debian on reef arm64")
        self.assertIn("a codename (squid, tentacle, umbrella)", str(refused.exception))
        with self.assertRaises(ci_plan.Refused) as refused:
            ci_plan.request("/ci run roles debian on 18.2.0")
        self.assertIn("a codename (reef, squid, tentacle, umbrella)", str(refused.exception))

    def test_the_list_names_every_choice(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(ci_plan.main(["request", "/ci list"]), 0)
        for name in (*ci_plan.HELPERS, *ci_plan.SCENARIOS, *ci_plan.UNITS, *releases.VARIANTS, *releases.RELEASES,
                     *extension_test.TESTS["netem"], *ci_plan.codenames()):
            self.assertIn(name, output.getvalue())


class PublicationTests(unittest.TestCase):
    def test_a_helper_gets_its_complete_test_on_every_listed_release(self):
        for helper in extension_test.TESTS:
            with self.subTest(helper=helper):
                plan = ci_plan.helper_publication(helper)
                self.assertEqual(built(plan), {helper})
                self.assertEqual(set(tests(plan)), {
                    (helper, architecture, test, release) for architecture in releases.ARCHITECTURES
                    for test in extension_test.TESTS[helper] for release in releases.helper_releases(helper)})
                # A GitHub job matrix holds at most 256 jobs.
                self.assertLessEqual(max(len(cell["tests"]) for cell in plan["helpers"]), 256)
        for helper in ("clock-probe", "all", ""):
            with self.subTest(helper=helper), self.assertRaises(ci_plan.Refused):
                ci_plan.helper_publication(helper)

    def test_a_release_has_one_entry_for_each_available_base(self):
        bases = ci_plan.role_publication("18.2.0")["bases"]
        self.assertEqual([base["variant"] for base in bases], ["official", "ubuntu"])
        self.assertEqual({cell["architecture"] for cell in bases[0]["cohorts"]}, {"amd64", "arm64"})
        for value in ("all", "reef", "20.2.4,20.2.5", "", "1.2.3"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ci_plan.role_publication(value)


class CheckCommandTests(unittest.TestCase):
    def test_a_functional_test_pulls_and_checks_one_release(self):
        calls = []

        def execute(command, **_):
            calls.append(command)
            return mock.Mock(returncode=0)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(extension_test.main(["netem", "rate", "--release", "18.2.0", "--image", "helper",
                                                  "--architecture", "arm64"], execute), 0)
        targets = releases.helper_targets("netem", "18.2.0")
        self.assertEqual([call[-1] for call in calls[:-1]], targets)
        self.assertEqual(calls[-1][2:], ["--extension", "netem", "--image", "helper", "--platform", "linux/arm64",
                                         "--functional", "--rate", "--target", targets[0], "--target", targets[1]])
        with self.assertRaisesRegex(ValueError, "GLIBC_2.34"):
            extension_test.main(["clock", "load", "--release", "18.2.0", "--image", "helper"], execute)

    def test_a_scenario_runs_with_the_roles_it_needs(self):
        self.assertEqual(set(scenario.images("rgw-multisite", "20.2.4", "official")), {"essential", "rgw", "all"})
        self.assertEqual(set(scenario.images("rbd", "20.2.4", "official")), {"essential", "client", "all", "mgr-modules"})
        self.assertEqual(set(scenario.images("rbd", "20.2.4", "debian")), {"essential", "client", "all"})


if __name__ == "__main__":
    unittest.main()
