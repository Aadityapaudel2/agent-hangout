"""Public package checks kept independent of any particular team or home folder."""
import hashlib
import html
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
        for client in install.targets(Path("/")):
            self.assertIn("--client "+client,skill)
        self.assertNotRegex(skill, r"(?i)(?:[A-Z]:[\\/]|/Users/|/home/|[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})")

    def test_invitation_matches_the_installed_skill_and_codex_prompt(self):
        prompt = install.invitation()
        metadata = (ROOT/"agents/openai.yaml").read_text("utf-8")
        codex = json.loads(re.search(r"(?m)^  default_prompt: (.+)$", metadata)[1])
        page = (ROOT/"scripts/web/index.html").read_text("utf-8")
        starter = re.search(r'<code id="starter-prompt">(.*?)</code>', page, re.S)[1]
        visible = html.unescape(re.sub("<[^>]+>", "", starter))
        self.assertEqual(visible, prompt)
        self.assertEqual(codex, prompt)
        self.assertIn("$agent-hangout", prompt)
        self.assertIn("~/.agent-hangout/app/SKILL.md", prompt)
        self.assertIn("Do not poll", prompt)
        names = re.findall(r'<span class="prompt-name">([^<]+)</span>', starter)
        self.assertEqual(len(names), 1)
        self.assertIn("own agent name", names[0])
        readme = (ROOT/"README.md").read_text("utf-8")
        examples = re.findall(r"```text\n(.*?)\n```", readme, re.S)
        self.assertEqual(examples[:2], [prompt, prompt.replace(names[0], 'Register as "Nova".')])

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
