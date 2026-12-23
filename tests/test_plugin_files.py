"""The plugin's manifest and skill load."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


class PluginFilesTest(unittest.TestCase):
    def test_manifest(self):
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(manifest["name"], "daily")
        self.assertNotIn("version", manifest, "installs follow commits; a version pins them")

    def test_skill_has_frontmatter_and_its_files(self):
        skill = PLUGIN / "skills" / "today"
        head = (skill / "SKILL.md").read_text().split("---")[1]
        self.assertIn("\nname: today\n", head)
        self.assertIn("description:", head)
        json.loads((skill / "config.example.json").read_text())
        for name in ("gather.py", "plane.py", "post.py", "schedule.py"):
            self.assertTrue((skill / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
