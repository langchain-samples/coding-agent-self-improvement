"""Tests for LangSmith LLM Gateway raven-1 support and automatic /setup popup on missing/invalid keys."""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SI = ROOT / "skills" / "_lib" / "si.py"
VENDOR = ROOT / "skills" / "_lib" / "vendor" / "agent-trace-analyzer" / "scripts" / "analyze_traces.py"
sys.path.insert(0, str(ROOT / "skills" / "_lib"))

from selfimprove import config, server  # noqa: E402


def _load_vendor():
    spec = importlib.util.spec_from_file_location("_test_vendor_analyze_traces", str(VENDOR))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class LangSmithGatewayAndAutoSetupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="si-ls-test-"))
        self.ledger = self.tmp / "ledger"
        self.claude = self.tmp / "claude"
        self.codex = self.tmp / "codex"
        self.claude.mkdir()
        self.codex.mkdir()
        self._saved_env = dict(os.environ)
        for k in (
            "OPENROUTER_API_KEY", "LANGSMITH_API_KEY", "LANGSMITH_GATEWAY_API_KEY",
            "LANGSMITH_WORKSPACE_ID", "LANGSMITH_TENANT_ID", "RAVEN_PROVIDER",
            "SELF_IMPROVE_ANALYZER", "SELF_IMPROVE_REQUIRE_KEY", "SELF_IMPROVE_NO_OPEN",
        ):
            os.environ.pop(k, None)
        os.environ["SELF_IMPROVE_HOME"] = str(self.ledger)
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.claude)
        os.environ["CODEX_HOME"] = str(self.codex)

    def tearDown(self):
        # Stop any detached local setup server started during the test
        state_p = self.ledger / "ui" / "server.json"
        if state_p.is_file():
            try:
                pid = json.loads(state_p.read_text()).get("pid")
                if pid:
                    os.kill(pid, 15)
            except (OSError, ValueError):
                pass
        os.environ.clear()
        os.environ.update(self._saved_env)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _transcript(self):
        d = self.claude / "projects" / "-tmp-demo"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "sess-001.jsonl"
        lines = []
        for i, (role, txt) in enumerate([
            ("user", "fix bug"), ("assistant", "ok"), ("user", "run tests"), ("assistant", "done")
        ]):
            lines.append(json.dumps({
                "type": role, "sessionId": "sess-001", "cwd": "/tmp/demo",
                "timestamp": "2026-12-01T10:0%d:00.000Z" % i,
                "message": {"role": role, "content": txt},
            }))
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f

    def test_01_config_credentials_detection_and_preference(self):
        # Empty state
        c = config.raven_credentials()
        self.assertIsNone(c["provider"])
        self.assertIsNone(c["key"])

        # Save LangSmith key + workspace ID
        prov, path = config.save_api_key("lsv2_pt_abc123456", workspace_id="ws-123")
        self.assertEqual(prov, "langsmith")
        self.assertEqual(path.name, "langsmith.key")
        c = config.raven_credentials()
        self.assertEqual(c["provider"], "langsmith")
        self.assertEqual(c["key"], "lsv2_pt_abc123456")
        self.assertEqual(c["workspace_id"], "ws-123")
        self.assertIsNone(c["problem"])

        # Saving OpenRouter key switches preference to openrouter
        prov2, path2 = config.save_api_key("sk-or-v1-xyz789")
        self.assertEqual(prov2, "openrouter")
        self.assertEqual(path2.name, "openrouter.key")
        c2 = config.raven_credentials()
        self.assertEqual(c2["provider"], "openrouter")
        self.assertEqual(c2["key"], "sk-or-v1-xyz789")

        # Invalid key rejected
        with self.assertRaises(ValueError):
            config.save_api_key("not-a-valid-key")

    def test_02_analyze_traces_routes_langsmith_gateway_and_headers(self):
        mod = _load_vendor()
        captured = {}

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=300):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResp(json.dumps({"answers": {"q1": {"noul": 0.9}}}).encode("utf-8"))

        with mock.patch.object(mod.urllib.request, "urlopen", side_effect=fake_urlopen):
            res = mod.call_raven(
                [{"role": "user", "content": "hi"}],
                {"q1": {"type": "noul", "instructions": "test"}},
                "lsv2_sk_service_key_123",
                provider="langsmith",
                workspace_id="ws-999",
            )
        self.assertEqual(res["answers"]["q1"]["noul"], 0.9)
        self.assertEqual(captured["url"], "https://gateway.smith.langchain.com/v1/systemone")
        self.assertEqual(captured["body"]["model"], "raven-1")
        self.assertEqual(captured["headers"]["authorization"], "Bearer lsv2_sk_service_key_123")
        self.assertEqual(captured["headers"]["x-tenant-id"], "ws-999")

        # Workspace-scoped PAT omits X-Tenant-Id when workspace_id is None
        captured.clear()
        with mock.patch.object(mod.urllib.request, "urlopen", side_effect=fake_urlopen):
            mod.call_raven(
                [{"role": "user", "content": "hi"}],
                {"q1": {"type": "noul", "instructions": "test"}},
                "lsv2_pt_pat_key_123",
                provider="langsmith",
                workspace_id=None,
            )
        self.assertNotIn("x-tenant-id", captured["headers"])

        # Actionable hint on 404 from LangSmith gateway
        err = urllib.error.HTTPError(
            "https://gateway.smith.langchain.com/v1/systemone",
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"detail":"model not available"}'),
        )
        try:
            with mock.patch.object(mod.urllib.request, "urlopen", side_effect=err):
                with self.assertRaises(RuntimeError) as ctx:
                    mod.call_raven([], {}, "lsv2_pt_pat_key_123", retries=0, provider="langsmith")
            self.assertIn("Settings > AI Features", str(ctx.exception))
        finally:
            err.close()

    def test_03_missing_key_auto_opens_setup_ui_and_blocks_scan(self):
        self._transcript()
        env = dict(os.environ)
        env["SELF_IMPROVE_REQUIRE_KEY"] = "1"
        env["SELF_IMPROVE_NO_OPEN"] = "1"  # don't launch real browser in headless CI
        env["SELF_IMPROVE_ANALYZER"] = str(ROOT / "tests" / "fake_analyzer.py")
        p = subprocess.run(
            [sys.executable, str(SI), "scan", "--host", "codex", "--sources", "claude-code", "--yes"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("OpenRouter", p.stdout)
        self.assertIn("LangSmith", p.stdout)
        # Verify the local setup server started and setup-open.html was written
        setup_link = self.ledger / "ui" / "setup-open.html"
        self.assertTrue(setup_link.is_file(), "setup-open.html should be written automatically")
        self.assertIn("/setup?t=", setup_link.read_text(encoding="utf-8"))
        self.assertIsNotNone(server.running())

        # Once a valid LangSmith key is saved, scan proceeds normally
        config.save_langsmith_key("lsv2_pt_valid_key_12345")
        p2 = subprocess.run(
            [sys.executable, str(SI), "scan", "--host", "codex", "--sources", "claude-code", "--yes", "--detect-only"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        self.assertEqual(p2.returncode, 0, p2.stdout)

    def test_04_doctor_reports_langsmith_key_and_auto_opens_setup_when_missing(self):
        env = dict(os.environ)
        env["SELF_IMPROVE_REQUIRE_KEY"] = "1"
        env["SELF_IMPROVE_NO_OPEN"] = "1"
        p_missing = subprocess.run(
            [sys.executable, str(SI), "doctor", "--host", "codex", "--no-network"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        self.assertEqual(p_missing.returncode, 0, p_missing.stdout)
        self.assertIn("NOT FOUND", p_missing.stdout)
        self.assertIn("Opened the private setup page", p_missing.stdout)
        self.assertTrue((self.ledger / "ui" / "setup-open.html").is_file())

        config.save_langsmith_key("lsv2_pt_doctor_key_12345", workspace_id="ws-doc")
        p_ok = subprocess.run(
            [sys.executable, str(SI), "doctor", "--host", "codex", "--no-network"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        self.assertEqual(p_ok.returncode, 0, p_ok.stdout)
        self.assertIn("LangSmith", p_ok.stdout)
        self.assertIn("ws-doc", p_ok.stdout)
        self.assertIn("Ready.", p_ok.stdout)


if __name__ == "__main__":
    unittest.main()
