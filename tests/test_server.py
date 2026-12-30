"""Tests of the private page server that lets the user edit skills from the page.

The server runs in a thread on a random port; skills are set up through si.py exactly as the
agent would. Every test gets its own temp HOME, ledger, Claude config dir and Codex home.
"""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
LIB = REPO / "skills" / "_lib"
SI = LIB / "si.py"
sys.path.insert(0, str(LIB))

DRAFT = """---
name: learned-{slug}
description: Use when finishing a coding task, before saying the work is done.
---

# Run the tests before claiming success

Run the project's test command and read its output before saying anything works.

## Why this skill exists

Written from weakness W-001.
"""

ENV_KEYS = ("HOME", "SELF_IMPROVE_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "APPDATA")


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="si-server-"))
        self.home = self.tmp / "home"
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.ledger = self.tmp / "ledger"
        for d in (self.claude / "projects", self.codex / "sessions"):
            d.mkdir(parents=True)
        self.saved_env = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ.update(HOME=str(self.home), SELF_IMPROVE_HOME=str(self.ledger), CLAUDE_CONFIG_DIR=str(self.claude),
                          CODEX_HOME=str(self.codex), APPDATA=str(self.home / "AppData"))
        self.env = {k: v for k, v in os.environ.items()
                    if k != "CLAUDECODE" and not k.startswith("CODEX_") and not k.startswith("CLAUDE_")}
        self.env.update(CLAUDE_CONFIG_DIR=str(self.claude), CODEX_HOME=str(self.codex))
        from selfimprove import server
        self.server_mod = server
        self.httpd = server.make_server(quiet=True)
        self.port = self.httpd.server_address[1]
        self.token = self.httpd.token
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------------------------------------------------------------- helpers
    def si(self, *args, ok=True):
        p = subprocess.run([sys.executable, str(SI)] + list(args), env=self.env, capture_output=True, text=True, timeout=60)
        if ok:
            self.assertEqual(p.returncode, 0, "si.py %s failed:\n%s\n%s" % (" ".join(args), p.stdout, p.stderr))
        return p

    def request(self, method, path, body=None, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or "127.0.0.1:%d" % self.port}
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw.decode())
        except ValueError:
            return r.status, raw.decode()

    def save(self, slug, part, description, body, **kw):
        headers = {"X-Token": self.token}
        headers.update(kw.pop("headers", {}))
        return self.request("POST", "/api/skills/%s/save" % slug,
                            {"part": part, "description": description, "body": body}, headers=headers, **kw)

    def meta(self, slug):
        return json.loads((self.ledger / "skills" / slug / "meta.json").read_text())

    def weakness(self):
        spec = {"title": "Claims success without running tests", "summary": "Says it works before testing.",
                "question": {"type": "noul", "instructions": "Did the agent claim success without running tests?",
                             "criteria": {"true": "it did", "false": "it did not"}}}
        f = self.tmp / "spec.json"
        f.write_text(json.dumps(spec))
        self.si("weakness", "add", "--file", str(f))

    def staged_draft(self, slug="run-tests"):
        if not (self.ledger / "weaknesses.json").is_file():
            self.weakness()
        out = self.si("draft", "W-001", slug).stdout
        draft = Path(out.split("Write the skill to: ")[1].splitlines()[0].strip())
        draft.write_text(DRAFT.format(slug=slug))
        self.si("stage", slug, "--note", "test")
        return draft

    def installed(self, slug="run-tests"):
        self.staged_draft(slug)
        self.si("approve", slug)
        return {"claude-code": self.claude / "skills" / ("learned-" + slug) / "SKILL.md",
                "codex": self.codex / "skills" / ("learned-" + slug) / "SKILL.md"}

    # ---------------------------------------------------------------- tests
    def test_token_is_required(self):
        self.assertEqual(self.request("GET", "/")[0], 403)
        self.assertEqual(self.request("GET", "/?t=wrong")[0], 403)
        self.assertEqual(self.request("GET", "/health")[0], 403)
        status, html = self.request("GET", "/?t=" + self.token)
        self.assertEqual(status, 200)
        self.assertIn("What your agent learned", html)
        self.assertIn('"server": {"token": "%s"}' % self.token, html)
        self.assertEqual(self.request("GET", "/health?t=" + self.token)[0], 200)
        self.assertEqual(self.request("GET", "/etc/passwd?t=" + self.token)[0], 404)
        self.staged_draft()
        status, _ = self.save("run-tests", "draft", "x", "y", headers={"X-Token": "wrong"})
        self.assertEqual(status, 403)

    def test_bad_host_origin_and_content_type_rejected(self):
        self.assertEqual(self.request("GET", "/?t=" + self.token, host="evil.example:%d" % self.port)[0], 403)
        self.assertEqual(self.request("GET", "/?t=" + self.token, host="127.0.0.1")[0], 403)
        self.assertEqual(self.request("GET", "/?t=" + self.token, host="localhost:%d" % self.port)[0], 200)
        self.staged_draft()
        status, _ = self.save("run-tests", "draft", "Use when done.", "Body.", host="evil.example:%d" % self.port)
        self.assertEqual(status, 403)
        status, _ = self.save("run-tests", "draft", "Use when done.", "Body.", headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _ = self.request("POST", "/api/skills/run-tests/save", b"part=draft",
                                 headers={"X-Token": self.token, "Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        big = {"part": "draft", "description": "x", "body": "y" * (101 * 1024)}
        status, _ = self.request("POST", "/api/skills/run-tests/save", big, headers={"X-Token": self.token})
        self.assertEqual(status, 413)

    def test_draft_save_then_approve_records_your_edits(self):
        draft = self.staged_draft()
        staged_hash = self.meta("run-tests")["draft_staged_hash"]
        body = ("# Run the tests before claiming success\n\nRun `make test` and quote the last line.\n\n"
                "## Why this skill exists\n\nWritten from weakness W-001.")
        status, res = self.save("run-tests", "draft", "Use before saying a change works: tests, builds, scripts.", body,
                                headers={"Origin": "http://127.0.0.1:%d" % self.port})
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"])
        self.assertNotIn("warning", res)
        text = draft.read_text()
        self.assertTrue(text.startswith("---\nname: learned-run-tests\n"), text)
        self.assertIn("description: \"Use before saying a change works: tests, builds, scripts.\"", text)
        self.assertIn("Run `make test` and quote the last line.", text)
        self.assertIn("## Why this skill exists", text)
        self.assertEqual(self.meta("run-tests")["draft_staged_hash"], staged_hash)  # not re-staged
        self.assertEqual(self.meta("run-tests")["status"], "draft")  # nothing installed by saving
        self.assertFalse((self.claude / "skills" / "learned-run-tests").exists())
        self.si("approve", "run-tests")
        self.assertEqual(self.meta("run-tests")["versions"][-1]["author"], "agent + your edits")
        installed = (self.claude / "skills" / "learned-run-tests" / "SKILL.md").read_text()
        self.assertIn("Run `make test` and quote the last line.", installed)

    def test_draft_save_with_problem_saves_and_warns(self):
        self.staged_draft()
        status, res = self.save("run-tests", "draft", "TODO describe", "Body.")
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertIn("warning", res)

    def test_installed_save_creates_version_by_you_and_copies_to_codex(self):
        paths = self.installed()
        status, res = self.save("run-tests", "installed", "Use when finishing any coding task.",
                                "# Run the tests\n\nAlways run `pytest -q` first.")
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"], res)
        m = self.meta("run-tests")
        self.assertEqual(m["version"], 2)
        self.assertEqual(m["versions"][-1]["author"], "you")
        self.assertEqual(paths["claude-code"].read_text(), paths["codex"].read_text())
        self.assertIn("Always run `pytest -q` first.", paths["codex"].read_text())
        self.assertIn("name: learned-run-tests", paths["codex"].read_text())
        # the page now shows the new version
        status, html = self.request("GET", "/?t=" + self.token)
        self.assertIn("Always run `pytest -q` first.", html)

    def test_installed_save_refused_on_conflict(self):
        paths = self.installed()
        paths["claude-code"].write_text(paths["claude-code"].read_text() + "\nclaude edit\n")
        paths["codex"].write_text(paths["codex"].read_text() + "\ncodex edit\n")
        self.si("status")  # every command syncs first, which records the conflict
        self.assertTrue(self.meta("run-tests")["conflict"])
        before = paths["claude-code"].read_text()
        status, res = self.save("run-tests", "installed", "Use when done.", "New body.")
        self.assertEqual(status, 409)
        self.assertFalse(res["ok"])
        self.assertEqual(paths["claude-code"].read_text(), before)

    def test_unknown_slug_is_404(self):
        status, res = self.save("does-not-exist", "draft", "Use when done.", "Body.")
        self.assertEqual(status, 404)
        status, _ = self.save("../../etc", "draft", "Use when done.", "Body.")
        self.assertEqual(status, 404)

    def test_newline_in_description_rejected(self):
        draft = self.staged_draft()
        before = draft.read_text()
        status, res = self.save("run-tests", "draft", "line one\nname: evil", "Body.")
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])
        self.assertEqual(draft.read_text(), before)

    # ---------------------------------------------------------------- Claude account
    def post(self, slug, action, payload):
        return self.request("POST", "/api/skills/%s/%s" % (slug, action), payload, headers={"X-Token": self.token})

    def test_reveal_returns_export_path_without_opening_finder(self):
        self.staged_draft()
        with mock.patch.object(self.server_mod, "reveal_in_finder", return_value=True) as shown:
            status, res = self.post("run-tests", "reveal", {})
            self.assertEqual(status, 409)  # a draft can't go to the account yet
            shown.assert_not_called()
            self.si("approve", "run-tests")
            status, res = self.post("run-tests", "reveal", {"path": "/etc/passwd"})  # request input is ignored
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"] and res["revealed"])
        path = Path(res["path"])
        self.assertEqual(path.name, "learned-run-tests.md")
        self.assertTrue(path.is_file())
        self.assertTrue(str(path).startswith(str(self.ledger)))
        self.assertIn("name: learned-run-tests", path.read_text())
        shown.assert_called_once_with(path)
        self.assertTrue(path.with_suffix(".zip").is_file())
        status, _ = self.request("POST", "/api/skills/run-tests/reveal", {}, headers={"X-Token": "wrong"})
        self.assertEqual(status, 403)

    def test_account_endpoint_toggles_state_and_the_claude_code_copy(self):
        paths = self.installed()
        status, html = self.request("GET", "/?t=" + self.token)
        self.assertIn('"not_in_account": 1', html)
        cowork = self.home / "Documents" / "Claude learned skills"
        self.assertIn('"cowork_folder": %s' % json.dumps(str(cowork)), html)  # shown under Details
        self.assertEqual(self.post("run-tests", "account", {"added": "yes"})[0], 400)
        status, res = self.post("run-tests", "account", {"added": True})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["state"], "added")
        self.assertFalse(paths["claude-code"].exists())  # Claude Code now gets it from the account
        self.assertTrue(paths["codex"].is_file())
        self.assertEqual(self.meta("run-tests")["account"]["how"], "you")
        status, html = self.request("GET", "/?t=" + self.token)
        self.assertIn('"not_in_account": 0', html)
        status, res = self.post("run-tests", "account", {"added": False})
        self.assertEqual(status, 200, res)
        self.assertEqual(res["state"], "not-added")
        self.assertTrue(paths["claude-code"].is_file())  # restored
        self.assertEqual(self.post("nope", "account", {"added": True})[0], 404)

    def test_installed_save_on_account_only_skill(self):
        paths = self.installed()
        self.assertEqual(self.post("run-tests", "account", {"added": True})[1]["state"], "added")
        shutil.rmtree(paths["codex"].parent)  # no local copies left: it lives only in the account
        status, res = self.save("run-tests", "installed", "Use when finishing any coding task.",
                                "# Run the tests\n\nAlways run `pytest -q` first.")
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["account"], "changed")
        m = self.meta("run-tests")
        self.assertEqual((m["version"], m["versions"][-1]["author"]), (2, "you"))
        self.assertIn("Always run `pytest -q` first.", (self.ledger / "skills" / "run-tests" / "versions" / "v2" / "SKILL.md").read_text())
        self.assertFalse(paths["claude-code"].exists())  # still delivered by the account, not copied locally
        export = self.ledger / "exports" / "claude" / "learned-run-tests.md"
        self.assertIn("Always run `pytest -q` first.", export.read_text())  # ready to upload again
        cowork = self.home / "Documents" / "Claude learned skills"  # and ready for "sync my learned skills"
        self.assertIn("Always run `pytest -q` first.", (cowork / "learned-run-tests" / "SKILL.md").read_text())
        entry = json.loads((cowork / "SYNC.json").read_text())["skills"][0]
        self.assertEqual((entry["name"], entry["needs_sync"], entry["state"]), ("learned-run-tests", True, "changed"))

    def test_ensure_running_starts_and_reuses_a_detached_server(self):
        url = self.server_mod.ensure_running()
        if url is None:
            self.skipTest("this environment does not allow a local server")
        state = json.loads((self.ledger / "ui" / "server.json").read_text())
        try:
            self.assertEqual(oct((self.ledger / "ui" / "server.json").stat().st_mode & 0o777), "0o600")
            self.assertIn("?t=" + state["token"], url)
            self.assertEqual(self.server_mod.ensure_running(), url)  # reused, not a second server
        finally:
            try:
                os.kill(state["pid"], 15)
            except OSError:
                pass
        for _ in range(50):
            if not (self.ledger / "ui" / "server.json").exists():
                break
            time.sleep(0.1)
        self.assertFalse((self.ledger / "ui" / "server.json").exists())

    # ---------------------------------------------------------------- setup page
    def test_setup_page_and_key_save(self):
        env_patch = {
            "OPENROUTER_API_KEY": "",
            "LANGSMITH_API_KEY": "",
            "LANGSMITH_GATEWAY_API_KEY": "",
            "LANGSMITH_WORKSPACE_ID": "",
            "LANGSMITH_TENANT_ID": "",
        }
        with mock.patch.dict(os.environ, env_patch):
            self.assertEqual(self.request("GET", "/setup")[0], 403)
            status, html = self.request("GET", "/setup?t=" + self.token)
            self.assertEqual(status, 200)
            self.assertIn("Self-improvement setup", html)

            status, res = self.request("POST", "/api/setup/key", {"key": "not-an-openrouter-key"},
                                       headers={"X-Token": self.token})
            self.assertEqual(status, 400)
            self.assertFalse(res["ok"])

            secret = "sk-or-v1-test-key-secret-value-123456"
            status, res = self.request("POST", "/api/setup/key", {"key": secret},
                                       headers={"X-Token": self.token})
            self.assertEqual(status, 200, res)
            self.assertTrue(res["ok"])
            self.assertNotIn(secret, json.dumps(res))  # never echo the key back
            self.assertTrue(res["status"]["key_configured"])
            key_file = self.ledger / "openrouter.key"
            self.assertTrue(key_file.is_file())
            self.assertEqual(oct(key_file.stat().st_mode & 0o777), "0o600")
            self.assertEqual(key_file.read_text().strip(), secret)
            self.assertEqual(res["status"]["key_provider"], "openrouter")

            # Save a LangSmith API key (auto-detected from lsv2_ prefix) with optional workspace ID
            ls_secret = "lsv2_pt_test_langsmith_key_987654321"
            ws_id = "11111111-2222-3333-4444-555555555555"
            status, res = self.request(
                "POST",
                "/api/setup/key",
                {"key": ls_secret, "workspace_id": ws_id},
                headers={"X-Token": self.token},
            )
            self.assertEqual(status, 200, res)
            self.assertTrue(res["ok"])
            self.assertEqual(res["provider"], "langsmith")
            self.assertNotIn(ls_secret, json.dumps(res))  # never echo the key back
            self.assertTrue(res["status"]["key_configured"])
            self.assertEqual(res["status"]["key_provider"], "langsmith")
            self.assertEqual(res["status"]["key_source"], "langsmith.key")
            self.assertEqual(res["status"]["langsmith_workspace_id"], ws_id)
            ls_file = self.ledger / "langsmith.key"
            self.assertTrue(ls_file.is_file())
            self.assertEqual(oct(ls_file.stat().st_mode & 0o777), "0o600")
            self.assertEqual(ls_file.read_text().strip(), ls_secret)

            # Reject invalid LangSmith key when provider="langsmith"
            status, res = self.request(
                "POST",
                "/api/setup/key",
                {"key": "sk-or-v1-wrong-provider", "provider": "langsmith"},
                headers={"X-Token": self.token},
            )
            self.assertEqual(status, 400)
            self.assertFalse(res["ok"])

    def test_setup_import_endpoint(self):
        import base64
        # Arbitrary filesystem paths over HTTP must be rejected
        status, res = self.request("POST", "/api/setup/import", {"path": "/etc/passwd"},
                                   headers={"X-Token": self.token})
        self.assertEqual(status, 400)
        self.assertFalse(res["ok"])

        convs = [{"uuid": "c1", "name": "Imported chat", "created_at": "2026-12-01T10:00:00Z",
                  "chat_messages": [{"sender": "human", "text": "hello"}, {"sender": "assistant", "text": "hi"}]}]
        b64 = base64.b64encode(json.dumps(convs).encode()).decode("ascii")
        status, res = self.request("POST", "/api/setup/import", {"data_base64": b64},
                                   headers={"X-Token": self.token})
        self.assertEqual(status, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"]["imported"], 1)
        self.assertEqual(res["status"]["sources"]["cowork-cloud"], 1)


if __name__ == "__main__":
    unittest.main()
