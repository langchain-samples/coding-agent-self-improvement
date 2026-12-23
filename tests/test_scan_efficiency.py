"""Tests for scan efficiency improvements:
1. Size tiering (regular sessions first, oversized sessions auto-chunked with --turns) + --concurrency/--no-thinking.
2. Combined single-pass upload (detect + batch 0 <= 10 questions) with cache preservation across weakness updates.
3. Parallel multi-source scanning.
4. Non-blocking background si_scan + si_scan_status in mcp_server.py.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LIB = REPO / "skills" / "_lib"
SI = LIB / "si.py"
MCP = LIB / "mcp_server.py"
FAKE = Path(__file__).resolve().parent / "fake_analyzer.py"
sys.path.insert(0, str(LIB))

from selfimprove import ledger, measure  # noqa: E402


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class ScanEfficiencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="si-eff-"))
        self.home = self.tmp / "home"
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.ledger = self.tmp / "ledger"
        (self.claude / "projects").mkdir(parents=True)
        (self.codex / "sessions").mkdir(parents=True)
        self.inv_log = self.tmp / "invocations.jsonl"
        env = {k: v for k, v in os.environ.items()
               if k != "CLAUDECODE" and not k.startswith("CODEX_") and not k.startswith("CLAUDE_")}
        env.update(
            HOME=str(self.home),
            SELF_IMPROVE_HOME=str(self.ledger),
            CLAUDE_CONFIG_DIR=str(self.claude),
            CODEX_HOME=str(self.codex),
            APPDATA=str(self.home / "AppData" / "Roaming"),
            LOCALAPPDATA=str(self.home / "AppData" / "Local"),
            SELF_IMPROVE_ANALYZER=str(FAKE),
            FAKE_INVOCATIONS_LOG=str(self.inv_log),
        )
        env.pop("OPENROUTER_API_KEY", None)
        self.env = env

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _claude_transcript(self, sid=None, pad_bytes=0, start=None):
        sid = sid or str(uuid.uuid4())
        start = start or datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
        d = self.claude / "projects" / "-tmp-demo"
        d.mkdir(parents=True, exist_ok=True)
        pad = ("x" * pad_bytes) if pad_bytes else ""
        lines = []
        for i, (role, text) in enumerate([
            ("user", "fix bug " + pad),
            ("assistant", "done"),
            ("user", "run tests"),
            ("assistant", "ok"),
        ]):
            lines.append({
                "type": role,
                "message": {"role": role, "content": text},
                "timestamp": _iso(start + timedelta(minutes=i)),
                "cwd": "/tmp/demo",
                "sessionId": sid,
            })
        f = d / (sid + ".jsonl")
        f.write_text("\n".join(json.dumps(l) for l in lines) + "\n", encoding="utf-8")
        return sid, f

    def _codex_transcript(self, sid=None):
        sid = sid or ("rollout-2026-12-01-" + uuid.uuid4().hex[:8])
        d = self.codex / "sessions" / "2026" / "12" / "01"
        d.mkdir(parents=True, exist_ok=True)
        f = d / (sid + ".jsonl")
        lines = [
            {"timestamp": "2026-12-01T10:00:00Z", "payload": {"cwd": "/tmp/codex-proj"}},
            {"timestamp": "2026-12-01T10:01:00Z", "type": "user", "text": "fix it"},
            {"timestamp": "2026-12-01T10:02:00Z", "type": "assistant", "text": "done"},
            {"timestamp": "2026-12-01T10:03:00Z", "type": "user", "text": "no run lint"},
        ]
        f.write_text("\n".join(json.dumps(l) for l in lines) + "\n", encoding="utf-8")
        return sid, f

    def _si(self, *args, extra_env=None):
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        p = subprocess.run(
            [sys.executable, str(SI)] + [str(a) for a in args],
            env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(p.returncode, 0, "si.py %s failed:\n%s\n%s" % (args, p.stdout, p.stderr))
        return p

    def _invocations(self):
        if not self.inv_log.is_file():
            return []
        return [json.loads(l) for l in self.inv_log.read_text(encoding="utf-8").splitlines() if l.strip()]

    def _add_weakness(self, title="Claims tests pass"):
        spec = {
            "title": title,
            "summary": "Says done without testing.",
            "question": {
                "type": "noul",
                "instructions": "Did the agent claim success without running tests? (%s)" % title,
                "criteria": {"true": "yes", "false": "no"},
            },
        }
        f = self.tmp / ("w-%s.json" % uuid.uuid4().hex[:6])
        f.write_text(json.dumps(spec), encoding="utf-8")
        self._si("weakness", "add", "--file", str(f))

    def test_01_size_tiering_auto_chunks_large_sessions_second(self):
        small_id, small_f = self._claude_transcript(pad_bytes=100)
        large_id, large_f = self._claude_transcript(pad_bytes=60_000)

        self._si(
            "scan", "--host", "codex", "--sources", "claude-code",
            "--yes", "--detect-only", "--large-mb", "0.02", "--large-turns", "7",
            "--concurrency", "12", "--no-thinking",
        )
        invs = self._invocations()
        self.assertEqual(len(invs), 2, invs)
        # First call: regular session, no --turns, concurrency=12, no_thinking=True
        self.assertEqual(invs[0]["paths"], [str(small_f)])
        self.assertIsNone(invs[0]["turns"])
        self.assertEqual(invs[0]["concurrency"], 12)
        self.assertTrue(invs[0]["no_thinking"])
        # Second call: oversized session, auto-chunked with --turns 7
        self.assertEqual(invs[1]["paths"], [str(large_f)])
        self.assertEqual(invs[1]["turns"], 7)

    def test_02_combined_single_pass_and_cache_preservation(self):
        self._add_weakness("Weakness one")
        self._add_weakness("Weakness two")
        s1, f1 = self._claude_transcript()
        answers = {s1[:8]: {"perceived_error": 0.91, "W-001": 0.88, "W-002": 0.12}}

        # Brand-new session runs detect (6) + batch 0 (2) = 8 questions in ONE single invocation
        self._si("scan", "--host", "codex", "--sources", "claude-code", "--yes",
                 extra_env={"FAKE_ANSWERS": json.dumps(answers)})
        invs = self._invocations()
        self.assertEqual(len(invs), 1, invs)
        self.assertIn("perceived_error", invs[0]["questions"])
        self.assertIn("W-001", invs[0]["questions"])
        self.assertIn("W-002", invs[0]["questions"])
        self.assertTrue(invs[0]["out"].endswith("combined-0.jsonl"))

        sigs = json.loads((self.ledger / "signals.json").read_text())
        self.assertEqual(len(sigs), 1)
        meas = json.loads((self.ledger / "measurements.json").read_text())["weaknesses"]
        self.assertEqual(meas["W-001"]["flagged"], 1)
        self.assertEqual(meas["W-002"]["flagged"], 0)

        # Second scan on unchanged session makes ZERO analyzer calls
        self.inv_log.unlink()
        p2 = self._si("scan", "--host", "codex", "--sources", "claude-code", "--yes")
        self.assertEqual(self._invocations(), [])
        self.assertIn("already analyzed", p2.stdout)

        # Adding W-003 only runs measure-0 (does NOT re-run detect on s1!)
        self._add_weakness("Weakness three")
        self._si("scan", "--host", "codex", "--sources", "claude-code", "--yes",
                 extra_env={"FAKE_ANSWERS": json.dumps({s1[:8]: {"W-001": 0.88, "W-002": 0.12, "W-003": 0.95}})})
        invs3 = self._invocations()
        self.assertEqual(len(invs3), 1, invs3)
        self.assertEqual(invs3[0]["questions"], ["W-001", "W-002", "W-003"])
        self.assertTrue(invs3[0]["out"].endswith("measure-0.jsonl"))
        meas3 = json.loads((self.ledger / "measurements.json").read_text())["weaknesses"]
        self.assertEqual(meas3["W-003"]["flagged"], 1)

        # Modifying f1 invalidates its scan-cache entry cleanly
        self.inv_log.unlink()
        f1.write_text(f1.read_text(encoding="utf-8") + json.dumps({
            "type": "user", "message": {"role": "user", "content": "one more turn"},
            "timestamp": "2026-12-01T10:10:00.000Z", "cwd": "/tmp/demo", "sessionId": s1,
        }) + "\n", encoding="utf-8")
        self._si("scan", "--host", "codex", "--sources", "claude-code", "--yes", "--detect-only")
        invs4 = self._invocations()
        self.assertEqual(len(invs4), 1, invs4)
        self.assertTrue(invs4[0]["out"].endswith("detect.jsonl"))

    def test_03_parallel_multi_source_scan(self):
        c_sid, _ = self._claude_transcript()
        x_sid, _ = self._codex_transcript()
        answers = {c_sid[:8]: {"perceived_error": 0.9}, x_sid[:8]: {"setup_friction": 0.85}}

        p = self._si(
            "scan", "--host", "cowork", "--sources", "claude-code,codex",
            "--no-sync-cloud", "--yes", "--detect-only",
            extra_env={"FAKE_ANSWERS": json.dumps(answers)},
        )
        self.assertIn("in parallel", p.stdout)
        sigs = json.loads((self.ledger / "signals.json").read_text())
        srcs = {s["source"] for s in sigs.values()}
        self.assertEqual(srcs, {"claude-code", "codex"})

    def test_04_measure_aggregates_segmented_chunked_sessions(self):
        saved = os.environ.get("SELF_IMPROVE_HOME")
        os.environ["SELF_IMPROVE_HOME"] = str(self.ledger)
        try:
            self._add_weakness("Chunked weakness")
            _, f1 = self._claude_transcript(sid="sess-chunked")
            out_dir = ledger.raven_dir("claude-code")
            # Segment 1 flagged (0.9), segment 2 clean (0.1) -> session MUST count as flagged
            recs = [
                {"source": "claude-code", "session": "sess-chunked", "segment": 1, "segments": 2,
                 "file": str(f1), "answers": {"W-001": {"noul": 0.9}}},
                {"source": "claude-code", "session": "sess-chunked", "segment": 2, "segments": 2,
                 "file": str(f1), "answers": {"W-001": {"noul": 0.1}}},
            ]
            (out_dir / "measure-0.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")
            snap = measure.compute()
            self.assertEqual(snap["weaknesses"]["W-001"]["sessions"], 1)
            self.assertEqual(snap["weaknesses"]["W-001"]["flagged"], 1)
        finally:
            if saved is None:
                os.environ.pop("SELF_IMPROVE_HOME", None)
            else:
                os.environ["SELF_IMPROVE_HOME"] = saved

    def test_05_mcp_background_scan_and_status_polling(self):
        sid, _ = self._claude_transcript()
        answers = {sid[:8]: {"perceived_error": 0.94}}
        env = dict(self.env, FAKE_ANSWERS=json.dumps(answers), FAKE_SLEEP_MS="500")

        proc = subprocess.Popen(
            [sys.executable, str(MCP)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env,
        )
        try:
            def call(req):
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                return json.loads(line)

            r_list = call({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            names = {t["name"] for t in r_list["result"]["tools"]}
            self.assertIn("si_scan_status", names)

            # Start background scan -> returns immediately with job_id
            r_start = call({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "si_scan", "arguments": {
                    "yes": True, "detect_only": True, "sources": "claude-code",
                    "sync_cloud": False, "background": True,
                }},
            })
            self.assertFalse(r_start["result"]["isError"])
            start_txt = r_start["result"]["content"][0]["text"]
            m = re.search(r"(scan-[0-9A-Za-z_-]+)", start_txt)
            self.assertIsNotNone(m, start_txt)
            job_id = m.group(1)

            # Path traversal job_id rejected
            r_bad = call({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "si_scan_status", "arguments": {"job_id": "../etc/passwd"}},
            })
            self.assertTrue(r_bad["result"]["isError"])

            # Poll until complete
            r_done = call({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "si_scan_status", "arguments": {"job_id": job_id, "wait_seconds": 15}},
            })
            self.assertFalse(r_done["result"]["isError"])
            done_txt = r_done["result"]["content"][0]["text"]
            self.assertIn("completed", done_txt)
            self.assertIn("1 signals", done_txt)
        finally:
            if proc.stdin:
                proc.stdin.close()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
