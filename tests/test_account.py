"""Claude account flow: export files, `added` / `not-added`, detection from the desktop app's
local copy of account skills, and what sync does for skills that live in the account.

Same isolation as test_cli.py: temp HOME, ledger, Claude config dir and Codex home; no network.
"""
import json
import shutil
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_cli as _cli  # noqa: E402  (module import, so its tests are not collected twice)

VALID_SKILL = _cli.VALID_SKILL  # use _cli.CLITest below; a module-level TestCase name would be collected twice

UPDATED_SKILL = VALID_SKILL + "\nQuote the test summary line in your reply.\n"


class AccountTest(unittest.TestCase):
    # reuse test_cli's isolation and helpers without re-running its tests
    setUp = _cli.CLITest.setUp
    tearDown = _cli.CLITest.tearDown
    si = _cli.CLITest.si
    read = _cli.CLITest.read
    meta = _cli.CLITest.meta
    add_weakness = _cli.CLITest.add_weakness
    installed = _cli.CLITest.installed
    install_skill = _cli.CLITest.install_skill

    slug = "run-tests"
    name = "learned-run-tests"

    # ---------------------------------------------------------------- helpers
    def export_md(self):
        return self.ledger / "exports" / "claude" / (self.name + ".md")

    def export_zip(self):
        return self.ledger / "exports" / "claude" / (self.name + ".zip")

    def update_skill(self, text=UPDATED_SKILL):
        """Draft, stage and approve a new version of the skill."""
        out = self.si("draft", "W-001", self.slug).stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text(text.format(slug=self.slug))
        self.si("stage", self.slug)
        return self.si("approve", self.slug)

    def account_cache(self, text):
        """Fake the desktop app's local copy of account skills."""
        base = (self.home / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
                / "skills-plugin" / "a" / "b")
        (base / "skills" / self.name).mkdir(parents=True, exist_ok=True)
        (base / "manifest.json").write_text(json.dumps(
            {"skills": [{"name": self.name, "enabled": True, "creatorType": "user"}]}))
        (base / "skills" / self.name / "SKILL.md").write_text(text)

    # ---------------------------------------------------------------- tests
    def test_01_approve_writes_upload_ready_files(self):
        paths = self.install_skill(self.slug)
        installed = (paths["codex"] / "SKILL.md").read_text()
        self.assertEqual(self.export_md().read_text(), installed)
        with zipfile.ZipFile(self.export_zip()) as z:
            names = z.namelist()
            self.assertEqual({n.split("/")[0] for n in names}, {self.name})
            self.assertIn(self.name + "/SKILL.md", names)
            self.assertEqual(z.read(self.name + "/SKILL.md").decode(), installed)
        p = self.si("add-to-claude", self.slug, "--no-reveal")
        self.assertIn(str(self.export_md()), p.stdout)
        self.assertIn("Upload skill", p.stdout)

    def test_02_added_moves_claude_code_to_account_and_updates_go_to_codex_only(self):
        paths = self.install_skill(self.slug)
        self.si("added", self.slug)
        self.assertFalse(paths["claude-code"].exists())
        self.assertTrue(paths["codex"].is_dir())
        self.assertIn("in your Claude account", self.si("skills").stdout)
        self.assertEqual(self.meta(self.slug)["account"]["how"], "you")

        out = self.update_skill().stdout
        self.assertIn("older version", out)
        self.assertFalse(paths["claude-code"].exists(), "an update must not reinstall the Claude Code copy")
        self.assertIn("Quote the test summary line", (paths["codex"] / "SKILL.md").read_text())
        self.assertIn("Quote the test summary line", self.export_md().read_text())
        self.assertIn("Claude account has an older version", self.si("skills").stdout)

    def test_02b_added_leaves_a_foreign_claude_code_folder_alone(self):
        paths = self.install_skill(self.slug)
        (paths["claude-code"] / ".self-improvement.json").unlink()  # no longer ours
        self.si("added", self.slug)
        self.assertTrue(paths["claude-code"].is_dir())

    def test_03_account_skill_hand_edit_and_no_local_copies(self):
        paths = self.install_skill(self.slug)
        self.si("added", self.slug)
        f = paths["codex"] / "SKILL.md"
        f.write_text(f.read_text() + "\nMy own line.\n")
        self.si("status")
        m = self.meta(self.slug)
        self.assertEqual(m["versions"][-1]["author"], "you")
        self.assertIn("My own line.", self.export_md().read_text())
        self.assertIn("Claude account has an older version", self.si("skills").stdout)

        shutil.rmtree(paths["codex"])  # nothing local left: it lives only in the account
        self.si("status")
        self.assertEqual(self.meta(self.slug)["status"], "installed")

    def test_03b_account_skill_survives_missing_codex_home(self):
        paths = self.install_skill(self.slug)
        self.si("added", self.slug)
        shutil.rmtree(self.codex)
        self.si("status")
        self.assertEqual(self.meta(self.slug)["status"], "installed")

    def test_04_detects_upload_from_the_desktop_app_cache(self):
        paths = self.install_skill(self.slug)
        v1 = (paths["codex"] / "SKILL.md").read_text()
        self.account_cache(v1)
        p = self.si("skills")
        self.assertIn("Noticed: %s is in your Claude account" % self.name, p.stdout)
        self.assertEqual(self.meta(self.slug)["account"]["how"], "detected")
        self.assertFalse(paths["claude-code"].exists())

        self.update_skill()  # the account still has v1
        self.assertIn("Claude account has an older version", self.si("skills").stdout)

        self.account_cache((paths["codex"] / "SKILL.md").read_text())  # the user re-uploaded
        p = self.si("skills")
        self.assertIn("Your Claude account has the latest %s" % self.name, p.stdout)
        self.assertIn("in your Claude account", p.stdout)
        self.assertNotIn("older version", p.stdout)

    def test_04b_hand_edit_is_kept_when_an_upload_is_detected(self):
        """Edit the Claude Code copy, then upload: the edit must be recorded before that copy is removed."""
        paths = self.install_skill(self.slug)
        edited = (paths["claude-code"] / "SKILL.md").read_text() + "\nMy own line.\n"
        (paths["claude-code"] / "SKILL.md").write_text(edited)
        self.account_cache(edited)  # the user uploaded the edited text
        self.si("skills")
        m = self.meta(self.slug)
        self.assertEqual(m["versions"][-1]["author"], "you")
        self.assertIn("My own line.", (paths["codex"] / "SKILL.md").read_text())
        self.assertIn("My own line.", self.export_md().read_text())
        self.assertFalse(paths["claude-code"].exists())
        self.assertIn("in your Claude account", self.si("skills").stdout)

    def test_05_not_added_reinstalls_claude_code_copy(self):
        paths = self.install_skill(self.slug)
        self.si("added", self.slug)
        self.assertFalse(paths["claude-code"].exists())
        self.si("not-added", self.slug)
        self.assertTrue((paths["claude-code"] / "SKILL.md").is_file())
        self.assertTrue((paths["claude-code"] / ".self-improvement.json").is_file())
        self.assertIn("not in your Claude account", self.si("skills").stdout)

    def test_06_retire_reminds_to_remove_from_account(self):
        self.install_skill(self.slug)
        self.si("added", self.slug)
        p = self.si("retire", self.slug)
        self.assertIn("remove it in the Claude app", p.stdout)


if __name__ == "__main__":
    unittest.main()
