"""End-to-end tests of si.py with a fake analyzer. No network, no real agent folders.

Every test gets its own temp HOME, ledger, Claude config dir and Codex home.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SI = REPO / "skills" / "_lib" / "si.py"
FAKE = Path(__file__).resolve().parent / "fake_analyzer.py"
UI_PY = REPO / "skills" / "_lib" / "selfimprove" / "ui.py"
HAS_UI = UI_PY.is_file() and "def render(" in UI_PY.read_text()

VALID_SKILL = """---
name: learned-{slug}
description: Use when finishing a coding task, before saying the work is done.
---

# Run the tests before claiming success

Run the project's test command and read its output before saying anything works.
"""


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class CLITest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="si-test-"))
        self.home = self.tmp / "home"
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.ledger = self.tmp / "ledger"
        (self.claude / "projects").mkdir(parents=True)
        (self.codex / "sessions").mkdir(parents=True)
        env = {k: v for k, v in os.environ.items()
               if k != "CLAUDECODE" and not k.startswith("CODEX_") and not k.startswith("CLAUDE_")}
        env.update(HOME=str(self.home), SELF_IMPROVE_HOME=str(self.ledger), CLAUDE_CONFIG_DIR=str(self.claude),
                   CODEX_HOME=str(self.codex), SELF_IMPROVE_ANALYZER=str(FAKE), APPDATA=str(self.home / "AppData"))
        env.pop("OPENROUTER_API_KEY", None)
        self.env = env

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------------------------------------------------------- helpers
    def si(self, *args, ok=True, answers=None, quote=None):
        env = dict(self.env)
        if answers is not None:
            env["FAKE_ANSWERS"] = json.dumps(answers)
        if quote is not None:
            env["FAKE_QUOTE"] = quote
        p = subprocess.run([sys.executable, str(SI)] + [str(a) for a in args], env=env,
                           capture_output=True, text=True, timeout=60)
        if ok is True:
            self.assertEqual(p.returncode, 0, "si.py %s failed:\n%s\n%s" % (" ".join(map(str, args)), p.stdout, p.stderr))
        elif ok is False:
            self.assertNotEqual(p.returncode, 0, "si.py %s should have failed:\n%s" % (" ".join(map(str, args)), p.stdout))
        return p

    def transcript(self, start=None, project="proj", extra_text="", sid=None):
        """Write a Claude Code transcript; returns its session id (file stem)."""
        sid = sid or str(uuid.uuid4())
        start = start or datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
        d = self.claude / "projects" / ("-tmp-" + project)
        d.mkdir(parents=True, exist_ok=True)
        lines = []
        for i, (role, text) in enumerate([("user", "please fix the bug"), ("assistant", "done " + extra_text),
                                          ("user", "no, run the tests"), ("assistant", "ok")]):
            lines.append({"type": role, "message": {"role": role, "content": text},
                          "timestamp": iso(start + timedelta(minutes=i)), "cwd": "/tmp/" + project, "sessionId": sid})
        f = d / (sid + ".jsonl")
        f.write_text("\n".join(json.dumps(l) for l in lines) + "\n")
        t = start.timestamp() + 600
        os.utime(f, (t, t))
        return sid

    def read(self, rel):
        return json.loads((self.ledger / rel).read_text())

    def meta(self, slug):
        return self.read("skills/%s/meta.json" % slug)

    def add_weakness(self, signals=None, qtype="noul", ok=True):
        spec = {"title": "Claims success without running tests", "summary": "Says it works before testing.",
                "question": {"type": qtype, "instructions": "Did the agent claim success without running tests?",
                             "criteria": {"true": "it did", "false": "it did not"}}}
        if signals:
            spec["signals"] = signals
        f = self.tmp / ("spec-%s.json" % uuid.uuid4().hex[:6])
        f.write_text(json.dumps(spec))
        return self.si("weakness", "add", "--file", f, ok=ok)

    def installed(self, slug):
        return {"claude-code": self.claude / "skills" / ("learned-" + slug),
                "codex": self.codex / "skills" / ("learned-" + slug)}

    def install_skill(self, slug="run-tests"):
        """Weakness W-001 + an approved skill. Returns installed paths."""
        if not (self.ledger / "weaknesses.json").is_file():
            self.add_weakness()
        out = self.si("draft", "W-001", slug).stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text(VALID_SKILL.format(slug=slug))
        self.si("stage", slug, "--note", "test")
        self.si("approve", slug)
        return self.installed(slug)

    # ---------------------------------------------------------------- tests
    def test_01_dry_run_uploads_nothing_and_scan_runs_without_yes(self):
        self.transcript()
        self.si("scan", "--host", "codex", "--sources", "claude-code", "--dry-run")
        self.assertEqual(list((self.ledger / "raven").glob("*/*.jsonl")) if (self.ledger / "raven").exists() else [], [])
        self.si("scan", "--host", "codex", "--sources", "claude-code", "--detect-only")
        self.assertTrue((self.ledger / "raven" / "claude-code" / "detect.jsonl").is_file())

    def test_02_scan_flags_only_problems_and_pack_shows_quotes(self):
        a = self.transcript()
        b = self.transcript()
        self.transcript()  # nothing flagged
        answers = {a[:8]: {"perceived_error": 0.9, "setup_friction": 0.4},
                   b[:8]: {"skill_correction": "agent_deviated"}}
        self.si("scan", "--host", "codex", "--sources", "claude-code", "--yes", "--detect-only", answers=answers)
        sig = self.read("signals.json")
        got = sorted((s["session"][:8], s["question"]) for s in sig.values())
        self.assertEqual(got, sorted([(a[:8], "perceived_error"), (b[:8], "skill_correction")]))
        pack = self.si("pack").stdout
        self.assertIn("fake quote for perceived_error in %s" % a, pack)
        self.assertIn("perceived_error (1)", pack)
        status = self.si("status").stdout
        self.assertIn("Signals: 2 (2 unassigned, 0 dismissed)", status)
        self.assertIn("Sessions analyzed: 3", status)

    def test_03_weakness_add_assigns_and_validates(self):
        a = self.transcript()
        self.si("scan", "--host", "codex", "--sources", "claude-code", "--yes", "--detect-only",
                answers={a[:8]: {"perceived_error": 0.9}})
        sid = next(iter(self.read("signals.json")))
        self.add_weakness(signals=[sid])
        self.assertEqual(self.read("assignments.json"), {sid: "W-001"})
        self.assertIn("Unassigned signals (0 shown of 0)", self.si("pack").stdout)
        p = self.add_weakness(qtype="choice", ok=False)
        self.assertIn("noul", p.stderr)
        self.assertEqual(len(self.read("weaknesses.json")), 1)

    def test_04_draft_stage_approve_and_authorship(self):
        self.add_weakness()
        out = self.si("draft", "W-001", "run-tests").stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        self.assertIn("real description", self.si("stage", "run-tests", ok=False).stderr)  # template untouched
        draft.write_text(VALID_SKILL.format(slug="run-tests") + "\nTODO: finish\n")
        self.assertIn("TODO", self.si("stage", "run-tests", ok=False).stderr)
        draft.write_text(VALID_SKILL.format(slug="wrong-name"))
        self.assertIn("frontmatter name", self.si("stage", "run-tests", ok=False).stderr)
        draft.write_text(VALID_SKILL.format(slug="run-tests"))
        self.si("stage", "run-tests")
        self.assertIn("learned-run-tests", self.si("drafts").stdout)
        self.si("approve", "learned-run-tests")  # prefix accepted
        for p in self.installed("run-tests").values():
            self.assertTrue((p / "SKILL.md").is_file(), p)
            self.assertTrue((p / ".self-improvement.json").is_file(), p)
        m = self.meta("run-tests")
        self.assertEqual((m["status"], m["version"], m["versions"][-1]["author"]), ("installed", 1, "agent"))
        self.assertEqual(self.read("weaknesses.json")[0]["status"], "active")
        # update: draft starts from installed text; a hand edit to the draft before approval is credited
        out = self.si("draft", "W-001", "run-tests").stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text(draft.read_text() + "\nAgent addition.\n")
        self.si("stage", "run-tests")
        draft.write_text(draft.read_text() + "\nUser tweak.\n")
        self.si("approve", "run-tests")
        m = self.meta("run-tests")
        self.assertEqual((m["version"], m["versions"][-1]["author"]), (2, "agent + your edits"))
        self.assertIn("User tweak.", (self.installed("run-tests")["codex"] / "SKILL.md").read_text())

    def test_05_hand_edit_is_kept_and_copied(self):
        paths = self.install_skill()
        f = paths["claude-code"] / "SKILL.md"
        f.write_text(f.read_text() + "\nMy own rule: use make test.\n")
        out = self.si("skills").stdout
        self.assertIn("Noticed:", out)
        m = self.meta("run-tests")
        self.assertEqual((m["version"], m["versions"][-1]["author"]), (2, "you"))
        self.assertIn("My own rule: use make test.", (paths["codex"] / "SKILL.md").read_text())
        self.assertIn("My own rule: use make test.", f.read_text())
        self.assertNotIn("Noticed:", self.si("skills").stdout)  # quiet once recorded

    def test_06_conflict_blocks_approve_until_resolved(self):
        paths = self.install_skill()
        self.si("draft", "W-001", "run-tests")
        self.si("stage", "run-tests")
        (paths["claude-code"] / "SKILL.md").write_text(VALID_SKILL.format(slug="run-tests") + "\nclaude edit\n")
        (paths["codex"] / "SKILL.md").write_text(VALID_SKILL.format(slug="run-tests") + "\ncodex edit\n")
        p = self.si("approve", "run-tests", ok=False)
        self.assertIn("conflict", (p.stdout + p.stderr).lower())
        self.assertTrue(self.meta("run-tests")["conflict"])
        self.si("resolve", "run-tests", "--keep", "codex")
        m = self.meta("run-tests")
        self.assertIsNone(m["conflict"])
        self.assertEqual(m["versions"][-1]["author"], "you")
        for p in paths.values():
            self.assertIn("codex edit", (p / "SKILL.md").read_text())

    def test_07_draft_older_than_hand_edit_needs_force(self):
        paths = self.install_skill()
        self.si("draft", "W-001", "run-tests")
        self.si("stage", "run-tests")
        f = paths["codex"] / "SKILL.md"
        f.write_text(f.read_text() + "\nuser line\n")
        p = self.si("approve", "run-tests", ok=False)
        self.assertIn("Re-draft", p.stderr)
        self.si("approve", "run-tests", "--force")
        self.assertEqual(self.meta("run-tests")["version"], 3)

    def test_08_lock_retire_and_name_collision(self):
        paths = self.install_skill()
        self.si("lock", "run-tests")
        self.assertIn("locked", self.si("draft", "W-001", "run-tests", ok=False).stderr)
        self.si("unlock", "run-tests")
        (paths["codex"] / ".self-improvement.json").unlink()  # no longer ours: retire must leave it
        self.si("retire", "run-tests")
        self.assertFalse(paths["claude-code"].exists())
        self.assertTrue(paths["codex"].exists())
        self.assertEqual(self.meta("run-tests")["status"], "retired")
        # a folder with the same name that this plugin did not install blocks the install
        mine = self.claude / "skills" / "learned-other"
        mine.mkdir(parents=True)
        (mine / "SKILL.md").write_text("user's own skill")
        out = self.si("draft", "W-001", "other").stdout
        Path(out.split("Write the skill to: ")[1].splitlines()[0].strip()).write_text(VALID_SKILL.format(slug="other"))
        self.si("stage", "other")
        self.assertIn("not installed by this plugin", self.si("approve", "other", ok=False).stderr)
        self.assertEqual((mine / "SKILL.md").read_text(), "user's own skill")

    def _measure(self, answers):
        self.si("scan", "--host", "codex", "--sources", "claude-code", "--yes", "--measure-only", answers=answers)
        return self.read("measurements.json")["weaknesses"]["W-001"]

    def test_09_measurement_before_after_and_loaded(self):
        self.add_weakness()
        answers = {}
        for i in range(4):  # before: 3 of 4 flagged
            sid = self.transcript(start=datetime(2025, 1, 1 + i, tzinfo=timezone.utc))
            answers[sid[:8]] = {"W-001": 0.9 if i < 3 else 0.1}
        self.install_skill()
        future = datetime.now(timezone.utc) + timedelta(days=1)
        after = []
        for i in range(3):
            sid = self.transcript(start=future + timedelta(hours=i), extra_text="loaded learned-run-tests" if i == 0 else "")
            answers[sid[:8]] = {"W-001": 0.1}
            after.append(sid)
        m = self._measure(answers)
        self.assertEqual(m["before"], {"n": 4, "k": 3, "rate": 0.75})
        self.assertEqual(m["after"]["n"], 3)
        self.assertEqual(m["verdict"], "measuring")
        self.assertEqual(m["loaded"], {"n": 3, "k": 1, "rate": round(1 / 3, 4)})
        self.assertIn("needs 7 more sessions", self.si("measure").stdout)
        for i in range(7):  # 10 after-sessions, 1 flagged -> working
            sid = self.transcript(start=future + timedelta(days=1, hours=i))
            answers[sid[:8]] = {"W-001": 0.9 if i == 0 else 0.1}
        m = self._measure(answers)
        self.assertEqual((m["after"]["n"], m["after"]["k"], m["verdict"]), (10, 1, "improving"))
        self.assertEqual(self.read("weaknesses.json")[0]["status"], "improving")
        for k in answers:  # now every session shows the weakness -> not working
            answers[k] = {"W-001": 0.9}
        m = self._measure(answers)
        self.assertEqual(m["verdict"], "not-improving")

    def test_10_capture_prints_that_sessions_signals(self):
        a = self.transcript()
        b = self.transcript()
        out = self.si("capture", "--host", "codex", "--source", "claude-code", "--session", a[:8], "--yes",
                      answers={a[:8]: {"overclaimed_success": 0.95}, b[:8]: {"perceived_error": 0.95}}).stdout
        self.assertIn("overclaimed_success", out)
        self.assertIn("fake quote for overclaimed_success in %s" % a, out)
        self.assertNotIn(b, out)
        self.assertEqual({s["origin"] for s in self.read("signals.json").values()}, {"capture"})

    @unittest.skipUnless(HAS_UI, "selfimprove/ui.py not available yet")
    def test_11_ui_renders_and_escapes(self):
        a = self.transcript()
        self.si("scan", "--host", "codex", "--sources", "claude-code", "--yes", "--detect-only",
                answers={a[:8]: {"perceived_error": 0.9}}, quote="bad </script><script>alert(1)</script>")
        sid = next(iter(self.read("signals.json")))
        self.add_weakness(signals=[sid])
        self.si("ui")
        html = (self.ledger / "ui" / "index.html").read_text()
        self.assertIn("Claims success without running tests", html)
        self.assertNotIn("</script><script>alert(1)", html)
        self.assertIn("<\\/script>", html)


if __name__ == "__main__":
    unittest.main()
