"""Check links and the self-contained skill even on case-insensitive filesystems."""

import csv
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/mp3-to-flp"


class Publication(unittest.TestCase):
    def test_relative_links(self):
        for page in [ROOT / "README.md", *SKILL.rglob("*.md")]:
            text = page.read_text(encoding="utf-8")
            for url in re.findall(r"\]\(([^)]+)\)", text):
                ref = urlsplit(url)
                if ref.scheme or not ref.path:
                    continue
                with self.subTest(page=page.name, url=url):
                    target = (page.parent / unquote(ref.path)).resolve()
                    parent = ROOT if page.parent == ROOT else SKILL
                    self.assertTrue(target.is_relative_to(parent))
                    for segment in target.relative_to(parent).parts:
                        self.assertIn(segment, {p.name for p in parent.iterdir()})
                        parent /= segment

    def test_template_matches_example(self):
        def headings(filename):
            with (SKILL / "assets" / filename).open(encoding="utf-8-sig", newline="") as f:
                return next(csv.reader(f))

        self.assertEqual(headings("events.csv"), headings("example.csv"))

    def test_skill_entry(self):
        page = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        header, body = page.removeprefix("---\n").split("\n---\n", 1)
        self.assertIn(f"name: {SKILL.name}", header.splitlines())
        self.assertIn("description: ", header)
        for page in (SKILL / "references").glob("*.md"):
            self.assertIn("references/" + page.name, body)


if __name__ == "__main__":
    unittest.main()
