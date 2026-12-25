import json
from pathlib import Path
import tempfile
import unittest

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
