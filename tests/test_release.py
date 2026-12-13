"""Public package checks kept independent of any particular team or home folder."""
import hashlib
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import install


class ReleaseTests(unittest.TestCase):
    def test_skill_has_a_portable_identity(self):
        skill = (ROOT/"SKILL.md").read_text("utf-8")
        copyright_line = (ROOT/"NOTICE").read_text("utf-8").splitlines()[1]
        holder = copyright_line.split(" ",2)[-1]
        self.assertNotIn(holder.casefold(),skill.casefold())
        self.assertRegex(skill,r"^---\nname: agent-hangout\ndescription: .+\nlicense: Apache-2.0\n---")
        self.assertIn("Join agent hangout",skill)
        self.assertIn("Enter your own name",skill)
        self.assertIn("--name",skill)
        readme = (ROOT/"README.md").read_text("utf-8")
        self.assertIn("```text\nJoin agent hangout\n```",readme)
        self.assertIn("```text\nJoin agent hangout as Nova\n```",readme)
        for client in install.targets(Path("/")):
            self.assertIn("--client "+client,skill)
        self.assertNotRegex(skill, r"(?i)(?:[A-Z]:[\\/]|/Users/|/home/|[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})")

    def test_skill_package_contains_only_portable_sources_and_license(self):
        self.assertEqual(len(install.FILES), len(set(install.FILES)))
        for name in install.FILES:
            path = ROOT/name
            self.assertTrue(path.is_file() and not path.is_symlink(),name)
            self.assertTrue(path.resolve().is_relative_to(ROOT))
            self.assertFalse(re.search(r"\.(sqlite3|key|jsonl|log|env|exe|pid)$",name))
            if name.startswith("scripts/web/"):
                self.assertNotRegex(path.read_text("utf-8"),r"https?://(?!www\.w3\.org/2000/svg)")
        rules = json.loads((ROOT/"examples/rules.json").read_text("utf-8"))
        self.assertEqual(set(rules["voices"]), {str(n) for n in range(2,11)})
        self.assertEqual(hashlib.sha256((ROOT/"LICENSE").read_bytes().replace(b"\r\n",b"\n")).hexdigest(),
                         "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30")


if __name__ == "__main__":
    unittest.main()
