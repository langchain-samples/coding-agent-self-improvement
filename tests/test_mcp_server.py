"""End-to-end tests of the bundled local stdio MCP server (skills/_lib/mcp_server.py).

Spawns mcp_server.py as a real subprocess speaking newline-delimited JSON-RPC 2.0 over stdin/stdout,
verifying that zero non-JSON-RPC output leaks to stdout and that the full Cowork loop works:
initialize -> tools/list -> si_doctor -> si_scan -> si_pack -> si_weakness -> si_draft_skill ->
si_manage_skill(approve + get_sync_bundle + added).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MCP = REPO / "skills" / "_lib" / "mcp_server.py"
FAKE = Path(__file__).resolve().parent / "fake_analyzer.py"

VALID_SKILL = """---
name: learned-verify-tests
description: Use before saying a coding fix is complete.
---

# Verify tests before claiming done

Run the test command and quote the summary line before reporting completion.

## Why this skill exists

Written from weakness W-001.
"""


class MCPServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="si-mcp-"))
        self.home = self.tmp / "home"
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.ledger = self.tmp / "ledger"
        (self.claude / "projects").mkdir(parents=True)
        (self.codex / "sessions").mkdir(parents=True)
        env = {k: v for k, v in os.environ.items()
               if k != "CLAUDECODE" and not k.startswith("CODEX_") and not k.startswith("CLAUDE_")}
        env.update(
            HOME=str(self.home),
            SELF_IMPROVE_HOME=str(self.ledger),
            CLAUDE_CONFIG_DIR=str(self.claude),
            CODEX_HOME=str(self.codex),
            APPDATA=str(self.home / "AppData"),
            SELF_IMPROVE_ANALYZER=str(FAKE),
        )
        env.pop("OPENROUTER_API_KEY", None)
        self.env = env

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _transcript(self, sid=None):
        sid = sid or str(uuid.uuid4())
        start = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
        d = self.claude / "projects" / "-tmp-demo"
        d.mkdir(parents=True, exist_ok=True)
        lines = []
        for i, (role, text) in enumerate([("user", "fix bug"), ("assistant", "done"), ("user", "run tests")]):
            lines.append({
                "type": role,
                "message": {"role": role, "content": text},
                "timestamp": (start + timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "cwd": "/tmp/demo",
                "sessionId": sid,
            })
        f = d / (sid + ".jsonl")
        f.write_text("\n".join(json.dumps(l) for l in lines) + "\n")
        return sid

    def _rpc(self, requests, extra_env=None):
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, str(MCP)],
            input=payload,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # Every single stdout line MUST be valid JSON-RPC (no stray print leaks!)
        responses = {}
        for line in proc.stdout.splitlines():
            self.assertTrue(line.strip())
            msg = json.loads(line)
            self.assertEqual(msg.get("jsonrpc"), "2.0")
            responses[msg.get("id")] = msg
        return responses

    def test_01_manifest_and_mcp_json_structure(self):
        mcp_cfg = json.loads((REPO / ".mcp.json").read_text())
        srv = mcp_cfg["mcpServers"]["self-improvement"]
        self.assertEqual(srv["command"], "python3")
        self.assertEqual(srv["args"], ["${CLAUDE_PLUGIN_ROOT}/skills/_lib/mcp_server.py"])
        self.assertNotIn("user_config", json.dumps(mcp_cfg))
        plugin_cfg = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())
        self.assertNotIn("skills", plugin_cfg, "default skills/ scan should not be duplicated in plugin.json")

    def test_02_full_mcp_cowork_loop(self):
        sid = self._transcript()
        answers = {sid[:8]: {"perceived_error": 0.93}}

        res = self._rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "si_doctor", "arguments": {"no_network": True}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "si_scan", "arguments": {"sources": "claude-code", "sync_cloud": False}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "si_scan", "arguments": {"dry_run": True, "sources": "claude-code", "sync_cloud": False}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "si_scan", "arguments": {"yes": True, "detect_only": True,
                                                         "sources": "claude-code", "sync_cloud": False}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
             "params": {"name": "si_pack", "arguments": {}}},
        ], extra_env={"FAKE_ANSWERS": json.dumps(answers)})

        self.assertEqual(res[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(res[2]["result"], {})
        tool_names = {t["name"] for t in res[3]["result"]["tools"]}
        self.assertTrue({"si_doctor", "si_open_setup", "si_sync_cloud_cowork", "si_scan", "si_pack",
                         "si_weakness", "si_draft_skill", "si_manage_skill", "si_open_ui"}.issubset(tool_names))
        self.assertIn("si_open_setup", res[4]["result"]["content"][0]["text"])
        self.assertTrue(res[5]["result"]["isError"])  # consent required
        self.assertFalse(res[6]["result"]["isError"])  # dry_run
        self.assertFalse(res[7]["result"]["isError"])  # yes
        self.assertIn("perceived_error", res[8]["result"]["content"][0]["text"])

        sig_id = next(iter(json.loads((self.ledger / "signals.json").read_text())))
        spec = {
            "title": "Claims success without running tests",
            "summary": "Says it works before testing.",
            "question": {
                "type": "noul",
                "instructions": "Did the agent claim success without running tests?",
                "criteria": {"true": "it did", "false": "it did not"},
            },
            "signals": [sig_id],
        }

        res2 = self._rpc([
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
             "params": {"name": "si_weakness", "arguments": {"action": "add", "spec": spec}}},
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call",
             "params": {"name": "si_draft_skill", "arguments": {
                 "action": "write_and_stage", "weakness": "W-001", "slug": "verify-tests",
                 "content": VALID_SKILL, "note": "first draft"}}},
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call",
             "params": {"name": "si_manage_skill", "arguments": {"action": "approve", "slug": "verify-tests"}}},
            {"jsonrpc": "2.0", "id": 13, "method": "tools/call",
             "params": {"name": "si_manage_skill", "arguments": {"action": "get_sync_bundle"}}},
            {"jsonrpc": "2.0", "id": 14, "method": "tools/call",
             "params": {"name": "si_manage_skill", "arguments": {"action": "added", "slug": "verify-tests"}}},
            {"jsonrpc": "2.0", "id": 15, "method": "tools/call",
             "params": {"name": "si_manage_skill", "arguments": {"action": "get_sync_bundle"}}},
        ])
        for rid in range(10, 16):
            self.assertFalse(res2[rid]["result"]["isError"], res2[rid])
        approve_text = res2[12]["result"]["content"][0]["text"]
        self.assertIn("name: learned-verify-tests", approve_text)
        bundle_before = json.loads(res2[13]["result"]["content"][0]["text"])
        self.assertEqual(len(bundle_before["skills"]), 1)
        self.assertTrue(bundle_before["skills"][0]["needs_sync"])
        self.assertIn("Verify tests before claiming done", bundle_before["skills"][0]["skill_md"])
        bundle_after = json.loads(res2[15]["result"]["content"][0]["text"])
        self.assertFalse(bundle_after["skills"][0]["needs_sync"])


if __name__ == "__main__":
    unittest.main()
