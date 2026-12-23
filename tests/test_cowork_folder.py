"""The visible "Claude learned skills" folder that the sync-learned-skills skill reads from inside Cowork:
a copy of every approved skill plus SYNC.json saying which ones the Claude account still needs.

Same isolation as test_cli.py: temp HOME (so ~/Documents lands under it), ledger, Claude config dir
and Codex home; no network.
"""
import json
import re
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_cli as _cli  # noqa: E402  (module import, so its tests are not collected twice)
import test_account as _acct  # noqa: E402

REPO = _cli.REPO


class CoworkFolderTest(unittest.TestCase):
    setUp = _cli.CLITest.setUp
    tearDown = _cli.CLITest.tearDown
    si = _cli.CLITest.si
    read = _cli.CLITest.read
    meta = _cli.CLITest.meta
    add_weakness = _cli.CLITest.add_weakness
    installed = _cli.CLITest.installed
    install_skill = _cli.CLITest.install_skill
    update_skill = _acct.AccountTest.update_skill

    slug = "run-tests"
    name = "learned-run-tests"

    # ---------------------------------------------------------------- helpers
    def folder(self):
        return self.home / "Documents" / "Claude learned skills"

    def sync_json(self):
        return json.loads((self.folder() / "SYNC.json").read_text())

    def entry(self, name=None):
        name = name or self.name
        found = [e for e in self.sync_json()["skills"] if e["name"] == name]
        return found[0] if found else None

    # ---------------------------------------------------------------- tests
    def test_01_no_folder_before_anything_is_installed(self):
        self.add_weakness()
        self.si("status")
        out = self.si("draft", "W-001", self.slug).stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text(_cli.VALID_SKILL.format(slug=self.slug))
        self.si("stage", self.slug)
        self.si("drafts")
        self.assertFalse(self.folder().exists(), "a staged draft must not reach the Cowork folder")

    def test_02_approve_mirrors_the_skill_and_marks_it_for_sync(self):
        paths = self.install_skill(self.slug)
        mirrored = self.folder() / self.name / "SKILL.md"
        self.assertEqual(mirrored.read_text(), (paths["codex"] / "SKILL.md").read_text())
        self.assertFalse((self.folder() / self.name / ".self-improvement.json").exists())
        e = self.entry()
        self.assertEqual(e["file"], self.name + "/SKILL.md")
        self.assertTrue(e["needs_sync"])
        self.assertEqual(e["state"], "not-added")
        self.assertEqual(e["version"], self.meta(self.slug)["version"])
        self.assertTrue((self.folder() / "README.md").is_file())
        self.assertIn("sync my learned skills", (self.folder() / "README.md").read_text())

    def test_03_added_update_and_hand_edit_change_sync_state(self):
        paths = self.install_skill(self.slug)
        self.si("added", self.slug)
        e = self.entry()
        self.assertFalse(e["needs_sync"])
        self.assertEqual(e["state"], "added")

        self.update_skill()  # the account now has an older version
        e = self.entry()
        self.assertTrue(e["needs_sync"])
        self.assertEqual(e["state"], "changed")
        self.assertIn("Quote the test summary line", (self.folder() / self.name / "SKILL.md").read_text())

        f = paths["codex"] / "SKILL.md"
        f.write_text(f.read_text() + "\nMy own line.\n")
        self.si("status")
        self.assertIn("My own line.", (self.folder() / self.name / "SKILL.md").read_text())
        self.assertTrue(self.entry()["needs_sync"])

    def test_04a_retire_not_in_account_removes_it(self):
        self.install_skill(self.slug)
        self.install_skill("other")
        self.si("retire", self.slug)
        self.si("status")
        self.assertFalse((self.folder() / self.name).exists())
        self.assertIsNone(self.entry())
        self.assertTrue((self.folder() / "learned-other" / "SKILL.md").is_file())

    def test_04b_retire_in_account_asks_for_removal(self):
        self.install_skill(self.slug)
        self.si("added", self.slug)
        self.si("retire", self.slug)
        self.si("status")
        self.assertFalse((self.folder() / self.name).exists())
        e = self.entry()
        self.assertTrue(e["remove_from_account"])
        self.assertFalse(e["needs_sync"])

    def test_04b2_removal_request_clears_once_gone_from_account(self):
        self.install_skill(self.slug)
        self.si("added", self.slug)
        self.si("retire", self.slug)
        self.si("status")  # no copy of the account on disk: keep asking
        self.assertTrue(self.entry()["remove_from_account"])
        base = (self.home / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
                / "skills-plugin" / "a" / "b")
        base.mkdir(parents=True)
        (base / "manifest.json").write_text(json.dumps({"skills": []}))  # the user deleted it
        self.si("status")
        self.assertIsNone(self.entry())
        self.assertNotIn("account", self.meta(self.slug))

    def test_04c_retire_updates_the_folder_without_another_command(self):
        self.install_skill(self.slug)
        self.si("retire", self.slug)
        self.assertFalse((self.folder() / self.name).exists(),
                         "retire should refresh the Cowork folder itself, not wait for the next command")

    def test_04d_leaves_other_folders_alone(self):
        self.install_skill(self.slug)
        mine = self.folder() / "my-notes"
        mine.mkdir()
        (mine / "a.md").write_text("keep me")
        self.si("status")
        self.assertTrue((mine / "a.md").is_file())

    def test_05_empty_setting_disables_the_folder(self):
        self.ledger.mkdir(parents=True, exist_ok=True)
        (self.ledger / "config.json").write_text(json.dumps({"cowork_folder": ""}))
        self.install_skill(self.slug)
        self.si("added", self.slug)
        self.assertFalse(self.folder().exists())

    def test_06_sync_skill_frontmatter(self):
        d = REPO / "skills" / "sync-learned-skills"
        text = (d / "SKILL.md").read_text()
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m, "SKILL.md needs YAML frontmatter")
        fm = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line and not line.startswith(" "))
        fm = {k.strip(): v.strip() for k, v in fm.items()}
        self.assertEqual(fm.get("name"), d.name)
        self.assertTrue(fm.get("description"))
        self.assertLessEqual(len(fm["description"]), 1024)
        self.assertNotIn("disable-model-invocation", m.group(1),
                         "a scheduled Cowork task must be able to invoke it")
        self.assertNotIn("allow_implicit_invocation: false", (d / "agents" / "openai.yaml").read_text())

    def test_07_cowork_only_machine_can_approve_without_claude_or_codex_home(self):
        shutil.rmtree(self.claude)
        shutil.rmtree(self.codex)
        self.add_weakness()
        out = self.si("draft", "W-001", self.slug).stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text(_cli.VALID_SKILL.format(slug=self.slug))
        self.si("stage", self.slug)
        self.si("approve", self.slug)
        self.assertEqual(self.meta(self.slug)["status"], "installed")
        self.assertTrue((self.folder() / self.name / "SKILL.md").is_file())
        # Subsequent sync/status must keep it installed (not treat empty targets as deleted)
        self.si("status")
        self.assertEqual(self.meta(self.slug)["status"], "installed")

    def test_08_validate_draft_rejects_cowork_forbidden_frontmatter(self):
        self.add_weakness()
        out = self.si("draft", "W-001", "claude-helper").stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text(_cli.VALID_SKILL.format(slug="claude-helper"))
        self.assertIn("reserved word", self.si("stage", "claude-helper", ok=False).stderr)

        out = self.si("draft", "W-001", "bad-desc").stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text("---\nname: learned-bad-desc\ndescription: Use when fixing <tags>.\n---\n\n# Body\n")
        self.assertIn("'<'", self.si("stage", "bad-desc", ok=False).stderr)

        draft.write_text("---\nname: learned-bad-desc\ndescription: Use when done: tests and lint.\n---\n\n# Body\n")
        self.assertIn("quoted", self.si("stage", "bad-desc", ok=False).stderr)

        draft.write_text('---\nname: learned-bad-desc\ndescription: "Use when done: tests and lint."\n---\n\n# Body\n')
        self.si("stage", "bad-desc")


if __name__ == "__main__":
    unittest.main()
