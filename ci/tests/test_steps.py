from contextlib import redirect_stdout
import io
from pathlib import Path
import unittest

from ci import steps
from check import extension_test
from catalog import releases
from ci import scenario


def tests(plan):
    return [(cell["helper"], cell["architecture"], item["test"], item["release"])
            for cell in plan["helpers"] for item in cell["tests"]]


def built(plan):
    return {cell["helper"] for cell in plan["helpers"]}


def cohorts(plan):
    return [(cell["release"], cell["variant"], cell["architecture"], *cell["scenarios"]) for cell in plan["roles"]]


class ChangedTests(unittest.TestCase):
    def test_documentation_starts_nothing(self):
        self.assertEqual(steps.changed(["README.md", "docs/MAINTAINING.md", "LICENSE", "extensions/netem/README.md"]),
                         {"units": [], "helpers": [], "roles": []})

    def test_the_generated_page_starts_the_test_that_compares_it_with_the_data(self):
        self.assertEqual(steps.changed([steps.GENERATED]), {"units": [{"area": "catalog", "python": "3.9"}],
                                                            "helpers": [], "roles": []})

    def test_a_catalogue_change_builds_nothing(self):
        plan = steps.changed(["catalog/releases.json", "catalog/bases.json", "docs/MAINTAINING.md"])
        self.assertEqual((plan["helpers"], plan["roles"]), ([], []))
        self.assertEqual({unit["area"] for unit in plan["units"]}, set(steps.UNITS))

    def test_a_helper_change_builds_that_helper_on_both_architectures(self):
        for path, helper in (("extensions/clock/Dockerfile", "clock"), ("check/extension_netem.py", "netem"),
                             ("check/extension_capture.py", "capture")):
            with self.subTest(path=path):
                plan = steps.changed([path])
                self.assertEqual([(cell["helper"], cell["architecture"]) for cell in plan["helpers"]],
                                 [(helper, "amd64"), (helper, "arm64")])
                self.assertEqual(plan["roles"], [])

    def test_a_shared_build_or_checker_change_checks_every_helper(self):
        for path in ("bin/build-extension", "bin/test-extension", "extensions/build.py", "check/role_check.py",
                     "check/extension_check.py", "check/extension_runtime.py",
                     "check/extension_test.py", ".github/workflows/helper-checks.yml"):
            with self.subTest(path=path):
                self.assertEqual(built(steps.changed([path])), set(steps.HELPERS))

    def test_a_role_build_change_uses_the_default_release_only(self):
        plan = steps.changed(["roles/extract.py"])
        self.assertEqual({release for release, *_ in cohorts(plan)}, {releases.DEFAULT})
        self.assertEqual({(variant, arch) for _, variant, arch in cohorts(plan)}, releases.cohorts(releases.DEFAULT))
        self.assertEqual({cell[1] for cell in cohorts(steps.changed(["distros/ubuntu-24.04/Dockerfile"]))}, {"ubuntu-24.04"})

    def test_a_base_is_built_with_a_release_that_uses_it(self):
        newest = {base: list(available)[-1] for base, available in releases.BASES.items()}
        for base, release in (("ubuntu-22.04", newest["ubuntu-22.04"]), ("debian-12", releases.DEFAULT),
                              ("alpine-3.23", newest["alpine-3.23"])):
            cells = cohorts(steps.changed(["distros/" + base + "/Dockerfile"]))
            self.assertEqual({cell[0] for cell in cells}, {release})
            self.assertEqual({cell[1] for cell in cells}, {base})
        # A file that several bases use builds each of them.
        for path in ("distros/source.py", "distros/write-deb-sources.sh"):
            self.assertEqual({cell[1] for cell in cohorts(steps.changed([path]))}, set(releases.BASES))

        # No CI build uses the code for a user's own Ceph.
        self.assertEqual(steps.changed(["distros/own_build.py", "distros/own-place.py"]), steps.steps(["distros"]))

    def test_no_change_starts_a_functional_test(self):
        everything = steps.changed([rule[0].replace("*", "x") for rule in steps.RULES])
        self.assertEqual(tests(everything), [])
        self.assertTrue(all(cell["scenarios"] == [] for cell in everything["roles"]))

    def test_an_unlisted_path_runs_every_host_test(self):
        self.assertEqual({unit["area"] for unit in steps.changed(["new-file"])["units"]}, set(steps.UNITS))

    def test_every_script_has_a_rule(self):
        root = Path(steps.__file__).parents[1]
        for area in ("bin", "catalog", "check", "ci", "distros", "extensions", "roles"):
            for path in (root / area).rglob("*"):
                name = path.relative_to(root).as_posix()
                if path.is_file() and "__pycache__" not in name and path.name != "__init__.py":
                    with self.subTest(path=name):
                        self.assertTrue(any(steps.fnmatchcase(name, rule[0]) for rule in (*steps.RULES, *(
                            (pattern,) for pattern in steps.DOCUMENTATION))))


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
                plan = steps.request(command)
                self.assertEqual(tests(plan), expected)
                self.assertEqual(built(plan), {command.split()[2]})
                self.assertEqual((plan["units"], plan["roles"]), ([], []))

    def test_role_and_unit_requests(self):
        for command, expected in (
                ("/ci run roles official on quincy", [(f"17.2.{p}", "official", a)
                                                     for p in range(9) for a in ("amd64", "arm64")]),
                ("/ci run roles official on 20.2.6", [("20.2.6", "official", a) for a in ("amd64", "arm64")]),
                ("/ci run roles debian-12 on 18.2.8", [("18.2.8", "debian-12", "amd64")]),
                ("/ci run scenario rbd-snapshot-mirror on 18.2.8 arm64", [("18.2.8", "official", "arm64", "rbd-snapshot-mirror")]),
                ("/ci run scenario rbd ubuntu-24.04 amd64", [(releases.DEFAULT, "ubuntu-24.04", "amd64", "rbd")])):
            with self.subTest(command=command):
                plan = steps.request(command)
                self.assertEqual(cohorts(plan), expected)
                self.assertEqual((plan["units"], plan["helpers"]), ([], []))
        self.assertEqual(steps.request("/ci run unit roles")["units"], [{"area": "roles", "python": "3.9"}])

    def test_all_is_explicit_and_selects_every_available_release(self):
        self.assertEqual({release for *_, release in tests(steps.request("/ci run clock on all"))},
                         set(extension_test.candidates("clock")))
        self.assertEqual({cell[0] for cell in cohorts(steps.request("/ci run roles on all"))}, set(releases.RELEASES))

    def test_unknown_names_and_combinations_are_refused_with_the_choices(self):
        for command, choice in (("/ci run nothing", "netem"), ("/ci run netem jitter", "packet-faults"),
                                ("/ci run netem on 1.2.3", "18.2.0"), ("/ci run clock on 18.2.0", "18.2.4"),
                                ("/ci run roles ubuntu", "ubuntu-24.04"), ("/ci run roles debian-12 on 18.2.0", "18.2.1"),
                                ("/ci run roles debian-12 on 18.2.8 arm64", "19.2.4"), ("/ci run scenario", "rgw-s3"),
                                ("/ci run scenario nothing", "rgw-s3"), ("/ci run unit nothing", "distros"),
                                ("/ci run capture check on 20.2.4", "traffic")):
            with self.subTest(command=command), self.assertRaises(steps.Refused) as refused:
                steps.request(command)
            self.assertIn(choice, str(refused.exception))
        for command in ("/ci run", "/ci run netem on", "/ci run on 18.2.0", "/ci run netem on 18.2.0 on 18.2.1",
                        "/ci run netem rate delay", "/ci run unit on 18.2.0", "/ci run blockio on 18.2.0"):
            with self.subTest(command=command), self.assertRaises(steps.Refused):
                steps.request(command)

    def test_a_refusal_offers_only_the_codenames_that_the_request_can_use(self):
        with self.assertRaises(steps.Refused) as refused:
            steps.request("/ci run roles debian-12 on reef arm64")
        self.assertIn("a codename (squid, tentacle, umbrella)", str(refused.exception))
        with self.assertRaises(steps.Refused) as refused:
            steps.request("/ci run roles debian-12 on 18.2.0")
        self.assertIn("a codename (reef, squid, tentacle, umbrella)", str(refused.exception))

    def test_the_list_names_every_choice(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(steps.main(["request", "/ci list"]), 0)
        for name in (*steps.HELPERS, *steps.SCENARIOS, *steps.UNITS, *releases.VARIANTS, *releases.RELEASES,
                     *extension_test.TESTS["netem"], *steps.codenames()):
            self.assertIn(name, output.getvalue())


class PublicationTests(unittest.TestCase):
    def test_a_helper_gets_its_complete_test_on_every_listed_release(self):
        for helper in extension_test.TESTS:
            with self.subTest(helper=helper):
                plan = steps.helper_publication(helper)
                self.assertEqual(built(plan), {helper})
                self.assertEqual(set(tests(plan)), {
                    (helper, architecture, test, release) for architecture in releases.ARCHITECTURES
                    for test in extension_test.TESTS[helper] for release in releases.helper_releases(helper)})
                # A GitHub job matrix holds at most 256 jobs.
                self.assertLessEqual(max(len(cell["tests"]) for cell in plan["helpers"]), 256)
        for helper in ("unknown", "all", ""):
            with self.subTest(helper=helper), self.assertRaises(steps.Refused):
                steps.helper_publication(helper)

    def test_a_release_has_one_entry_for_each_available_base(self):
        bases = steps.role_publication("18.2.0")["bases"]
        self.assertEqual([base["variant"] for base in bases], ["official", "ubuntu-22.04"])
        self.assertEqual([base["variant"] for base in steps.role_publication("19.2.4")["bases"]],
                         ["official", "debian-12", "ubuntu-22.04", "alpine-3.24"])
        self.assertEqual({cell["architecture"] for cell in bases[0]["cohorts"]}, {"amd64", "arm64"})
        for value in ("all", "reef", "20.2.4,20.2.5", "", "1.2.3"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                steps.role_publication(value)


class CheckCommandTests(unittest.TestCase):
    def test_a_functional_test_pulls_and_checks_one_release(self):
        pulls, checks = [], []
        with redirect_stdout(io.StringIO()):
            self.assertEqual(extension_test.run("netem", "rate", "helper", "linux/arm64", "18.2.0",
                                                execute=lambda command, check: pulls.append(command),
                                                checker=lambda *request: checks.append(request) or 0), 0)
        targets = releases.helper_targets("netem", "18.2.0")
        self.assertEqual([call[-1] for call in pulls], targets)
        self.assertEqual(checks, [("netem", "helper", "linux/arm64", "rate", targets, None)])
        with self.assertRaisesRegex(ValueError, "GLIBC_2.34"):
            extension_test.run("clock", "load", "helper", "linux/arm64", "18.2.0", execute=pulls.append)

    def test_a_scenario_runs_with_the_roles_it_needs(self):
        self.assertEqual(set(scenario.images("rgw-multisite", "20.2.4", "official")), {"essential", "rgw", "all"})
        self.assertEqual(set(scenario.images("rbd", "20.2.4", "official")), {"essential", "client", "all", "mgr-modules"})
        self.assertEqual(set(scenario.images("rbd", "20.2.4", "debian-12")), {"essential", "client", "all"})
        # A base without the aggregate runs the scenarios of the roles it has.
        self.assertEqual(set(scenario.images("rbd", "19.2.3", "alpine-3.23")), {"essential", "client"})
        with self.assertRaisesRegex(ValueError, "rbd-aux"):
            scenario.images("rbd-snapshot-mirror", "19.2.3", "alpine-3.23")


if __name__ == "__main__":
    unittest.main()
