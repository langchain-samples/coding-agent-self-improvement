"""Tests for cloud Cowork sync (macOS Chromium cookie decryption, SQLite reading, paginated
claude.ai session/event sync, incremental caching, and Claude Export data ZIP/JSON import).

No network, no real Claude Desktop files, no external packages.
"""
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LIB = REPO / "skills" / "_lib"
SI = LIB / "si.py"
FAKE = Path(__file__).resolve().parent / "fake_analyzer.py"
sys.path.insert(0, str(LIB))

from selfimprove import cowork_cloud, sources  # noqa: E402

ENV_KEYS = ("HOME", "SELF_IMPROVE_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "APPDATA", "SELF_IMPROVE_ANALYZER")


def _aes_cbc_encrypt_openssl(plain, password):
    key = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), b"saltysalt", 1003, dklen=16)
    return subprocess.check_output(
        ["openssl", "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", (b" " * 16).hex()],
        input=plain,
    )


class CoworkCloudTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="si-cloud-"))
        self.home = self.tmp / "home"
        self.claude = self.home / ".claude"
        self.codex = self.home / ".codex"
        self.ledger = self.tmp / "ledger"
        (self.claude / "projects").mkdir(parents=True)
        (self.codex / "sessions").mkdir(parents=True)
        self.saved = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ.update(
            HOME=str(self.home),
            SELF_IMPROVE_HOME=str(self.ledger),
            CLAUDE_CONFIG_DIR=str(self.claude),
            CODEX_HOME=str(self.codex),
            APPDATA=str(self.home / "AppData"),
            SELF_IMPROVE_ANALYZER=str(FAKE),
        )
        self.env = {k: v for k, v in os.environ.items()
                    if k != "CLAUDECODE" and not k.startswith("CODEX_") and not k.startswith("CLAUDE_")}
        self.env.update(CLAUDE_CONFIG_DIR=str(self.claude), CODEX_HOME=str(self.codex))

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_01_decrypt_chromium_cookie_legacy_and_v24(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl not installed")
        pw = "keychain-secret-pass"
        host = ".claude.ai"
        val = "sk-ant-sid01-test-token-value-9876543210"
        for v24 in (False, True):
            raw = (hashlib.sha256(host.encode()).digest() if v24 else b"") + val.encode()
            enc = b"v10" + _aes_cbc_encrypt_openssl(raw, pw)
            self.assertEqual(cowork_cloud.decrypt_chromium_cookie(host, enc, pw), val)
        with self.assertRaises(cowork_cloud.CloudCoworkError):
            cowork_cloud.decrypt_chromium_cookie(host, b"v99bad", pw)

    def test_02_read_desktop_cookies_filters_expired_and_decrypts(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl not installed")
        db = self.tmp / "Cookies"
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE cookies ("
            "host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER, last_access_utc INTEGER)"
        )
        pw = "pw-xyz"
        now = 13400000000000000
        enc_sk = b"v10" + _aes_cbc_encrypt_openssl(hashlib.sha256(b".claude.ai").digest() + b"sk-ant-sid01-live", pw)
        enc_old = b"v10" + _aes_cbc_encrypt_openssl(b"sk-ant-sid01-expired", pw)
        rows = [
            (".claude.ai", "sessionKey", "", enc_old, now - 10, 200),          # expired
            (".claude.ai", "sessionKey", "", enc_sk, now + 10_000, 100),       # valid
            (".claude.ai", "lastActiveOrg", "11111111-2222-3333-4444-555555555555", b"", 0, 50),
            (".other.com", "sessionKey", "wrong-host", b"", 0, 500),
        ]
        conn.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
        conn.close()

        cookies = cowork_cloud.read_desktop_cookies(db_path=db, password_fn=lambda: pw, now_micros=now)
        self.assertEqual(cookies["sessionKey"], "sk-ant-sid01-live")
        self.assertEqual(cookies["lastActiveOrg"], "11111111-2222-3333-4444-555555555555")

    def test_03_sync_paginates_filters_caches_and_scans_with_raven(self):
        org_uuid = "11111111-2222-3333-4444-555555555555"
        calls = []

        def fake_get(url, headers, cookie_hdr):
            calls.append(url)
            self.assertEqual(headers.get("x-organization-uuid"), org_uuid)
            self.assertEqual(headers.get("anthropic-beta"), "ccr-byoc-2025-07-29")
            self.assertIn("sessionKey=sk-live", cookie_hdr)
            if "/v1/code/sessions?tags=cowork-remote" in url and "cursor=" not in url:
                return {
                    "data": [
                        {"id": "cse_cloud001", "title": "Fix quarterly deck", "tags": ["cowork-remote"],
                         "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:15:00Z"},
                        {"id": "cse_other", "title": "Not cowork", "tags": ["claude-code-web"],
                         "created_at": "2026-12-01T09:00:00Z", "updated_at": "2026-12-01T09:05:00Z"},
                    ],
                    "next_cursor": "page2",
                }
            if "/v1/code/sessions?tags=cowork-remote" in url and "cursor=page2" in url:
                return {"data": [], "next_cursor": None}
            if "/v1/code/sessions/cse_cloud001/events" in url:
                return {
                    "data": [
                        {"event_id": "e1", "created_at": "2026-12-01T10:00:00Z",
                         "payload": {"type": "user", "message": {"role": "user", "content": "Update the deck"}}},
                        {"event_id": "e1", "created_at": "2026-12-01T10:00:00Z",  # duplicate
                         "payload": {"type": "user", "message": {"role": "user", "content": "Update the deck"}}},
                        {"event_id": "e2", "created_at": "2026-12-01T10:01:00Z",
                         "payload": {"type": "stream_event", "delta": "ignored"}},
                        {"event_id": "e3", "created_at": "2026-12-01T10:02:00Z",
                         "payload": {"type": "assistant", "parent_tool_use_id": "toolu_sub",
                                     "message": {"role": "assistant", "content": "subagent ignored"}}},
                        {"event_id": "e4", "created_at": "2026-12-01T10:03:00Z",
                         "payload": {"type": "assistant", "message": {"role": "assistant", "content": "Done"}}},
                    ],
                    "next_cursor": None,
                }
            raise AssertionError("Unexpected URL: %s" % url)

        creds = {"sessionKey": "sk-live", "lastActiveOrg": org_uuid}
        r1 = cowork_cloud.sync(cookies=creds, get_json=fake_get)
        self.assertEqual((r1["synced"], r1["updated"], r1["unchanged"], r1["total"]), (1, 0, 0, 1))
        files = sources.list_files("cowork-cloud")
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stem, "cse_cloud001")
        recs = [json.loads(l) for l in files[0].read_text().splitlines()]
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["uuid"], "e1")
        self.assertEqual(recs[0]["timestamp"], "2026-12-01T10:00:00Z")
        facts = sources.session_facts(files[0])
        self.assertEqual((facts["source"], facts["project"], facts["title"]),
                         ("cowork-cloud", "Cowork (cloud)", "Fix quarterly deck"))

        # Second sync with same stamp does not re-fetch events
        calls.clear()
        r2 = cowork_cloud.sync(cookies=creds, get_json=fake_get)
        self.assertEqual((r2["synced"], r2["unchanged"]), (0, 1))
        self.assertFalse(any("/events" in u for u in calls))

        # End-to-end scan through si.py + fake_analyzer
        env = dict(self.env, FAKE_ANSWERS=json.dumps({"cse_clou": {"perceived_error": 0.92}}))
        p = subprocess.run(
            [sys.executable, str(SI), "scan", "--host", "cowork", "--sources", "cowork-cloud",
             "--no-sync-cloud", "--yes", "--detect-only"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        sigs = json.loads((self.ledger / "signals.json").read_text())
        self.assertEqual(len(sigs), 1)
        sig = next(iter(sigs.values()))
        self.assertEqual((sig["source"], sig["title"]), ("cowork-cloud", "Fix quarterly deck"))

    def test_04_import_claude_export_zip_and_json(self):
        convs = [{
            "uuid": "conv-abc-123",
            "name": "Q3 budget review",
            "created_at": "2026-11-15T12:00:00Z",
            "updated_at": "2026-11-15T12:30:00Z",
            "chat_messages": [
                {"uuid": "m1", "sender": "human", "text": "Summarize Q3 spend", "created_at": "2026-11-15T12:00:00Z"},
                {"uuid": "m2", "sender": "assistant", "created_at": "2026-11-15T12:01:00Z",
                 "content": [
                     {"type": "thinking", "thinking": "check numbers"},
                     {"type": "tool_use", "id": "tu1", "name": "read_sheet", "input": {"file": "q3.xlsx"}},
                     {"type": "text", "text": "Here is the summary."},
                 ]},
            ],
        }]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("conversations.json", json.dumps(convs))
        zpath = self.tmp / "claude-export.zip"
        zpath.write_bytes(buf.getvalue())

        p = subprocess.run(
            [sys.executable, str(SI), "import-export", str(zpath)],
            env=self.env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        files = sources.list_files("cowork-cloud")
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stem, "conv-abc-123")
        facts = sources.session_facts(files[0])
        self.assertEqual((facts["source"], facts["title"]), ("cowork-cloud", "Q3 budget review"))
        recs = [json.loads(l) for l in files[0].read_text().splitlines()]
        self.assertEqual([r["type"] for r in recs], ["user", "assistant"])
        self.assertEqual(len(recs[1]["message"]["content"]), 3)

    def test_05_client_metadata_and_http_error_diagnostics(self):
        html = '<div data-version="1.2.3" data-git-hash="abc1234" data-build-timestamp="2026-12-20T00:00:00Z"></div>'
        meta = cowork_cloud._extract_client_metadata(html)
        self.assertEqual(meta, {
            "anthropic-client-version": "1.2.3",
            "anthropic-client-sha": "abc1234",
            "anthropic-client-build": "2026-12-20T00:00:00Z",
        })
        self.assertEqual(cowork_cloud._extract_client_metadata("<div>incomplete</div>"), {})

        raw = b"HTTP/2 403 \r\nCF-Mitigated: challenge\r\nContent-Type: text/html\r\n\r\n<html>Just a moment...</html>"
        st, hdrs, body = cowork_cloud._parse_curl_http_response(raw)
        self.assertEqual(st, 403)
        self.assertEqual(hdrs["cf-mitigated"], "challenge")
        with self.assertRaises(cowork_cloud.CloudCoworkError) as cm:
            cowork_cloud._raise_http_error("https://claude.ai/v1/code/sessions", st, hdrs, body, "curl")
        self.assertIn("Cloudflare challenged", str(cm.exception))
        self.assertIn("curl-cffi", str(cm.exception))

        with self.assertRaises(cowork_cloud.CloudCoworkError) as cm2:
            cowork_cloud._raise_http_error(
                "https://claude.ai/v1/code/sessions",
                403,
                {"content-type": "application/json; charset=utf-8"},
                json.dumps({"error": {"message": "Permission denied for org"}}),
                "uv+curl_cffi",
            )
        self.assertIn("Permission denied for org", str(cm2.exception))
        self.assertNotIn("Cloudflare challenged", str(cm2.exception))


if __name__ == "__main__":
    unittest.main()
