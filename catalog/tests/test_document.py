import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from catalog import document, releases


class CatalogueDocumentTests(unittest.TestCase):
    def test_the_page_matches_the_release_data(self):
        self.assertEqual(document.PAGE.read_text(), document.render(),
                         "docs/CATALOGUE.md is stale; run: python3 -m catalog.document")

    def test_the_page_covers_every_published_release_and_variant(self):
        page = document.render()
        for name in releases.published():
            row = next(line for line in page.splitlines() if line.startswith("| " + name + " | "))
            for variant, architectures in releases.published_architectures(name).items():
                with self.subTest(release=name, variant=variant):
                    self.assertIn(", ".join(architectures), row)

    def test_a_release_before_its_first_publication_is_listed_as_not_published(self):
        entry = {key: value for key, value in releases.release("19.2.0").items() if key not in ("published", "helpers")}
        with mock.patch.dict(releases.RELEASES, {"19.2.0": entry}):
            page = document.render()
        self.assertFalse([line for line in page.splitlines() if line.startswith("| 19.2.0 |")])
        unpublished = page.split("## Not published")[1]
        official = next(line for line in unpublished.splitlines() if line.startswith("| official |"))
        self.assertIn("19.2.0", official)
        self.assertIn("`mgr-modules`", official)
        for base in ("debian-12", "ubuntu-22.04"):
            with self.subTest(base=base):
                self.assertIn("| " + base + " | 19.2.0 |", unpublished)

    def test_the_role_table_says_every_release_only_for_full_coverage(self):
        def covered(names):
            rows = [line.split(" | ") for line in document.role_table(names).splitlines()[2:]]
            return {row[0].strip("| `"): row[1] for row in rows}
        # 18.2.0 has no Debian packages, so no debian image.
        self.assertEqual(covered(["18.2.0", "18.2.1"]), {
            "official": "every release", "debian": "every release that has `debian` images", "ubuntu": "every release"})
        self.assertEqual(covered(["18.2.1"])["debian"], "every release")

    def test_a_note_names_catalogued_releases_and_a_real_gap(self):
        gap = {"base": "debian-12", "releases": ["18.2.0"], "architectures": ["arm64"], "reason": "none"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "releases.json"
            for defects, gaps, valid in (([], [gap], True), ([{"releases": ["18.2.3"], "defect": "x"}], [], False),
                                         ([], [{**gap, "releases": ["20.2.6"]}], False)):
                path.write_text(json.dumps({"defects": defects, "gaps": gaps}))
                with self.subTest(defects=defects, gaps=gaps):
                    if valid:
                        self.assertEqual(document.load_notes(path), (defects, gaps))
                    else:
                        with self.assertRaises(ValueError):
                            document.load_notes(path)


if __name__ == "__main__":
    unittest.main()
