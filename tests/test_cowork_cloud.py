"""Tests for cloud Cowork sync (macOS & Windows Chromium cookie decryption, AES-256-GCM,
Windows Local State + DPAPI + MSIX paths, SQLite reading, paginated claude.ai session/event sync,
incremental caching, and Claude Export data ZIP/JSON import).

No network, no real Claude Desktop files, no external packages.
"""
import base64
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
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
LIB = REPO / "skills" / "_lib"
SI = LIB / "si.py"
FAKE = Path(__file__).resolve().parent / "fake_analyzer.py"
sys.path.insert(0, str(LIB))

from selfimprove import cowork_cloud, server, sources  # noqa: E402

ENV_KEYS = ("HOME", "SELF_IMPROVE_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "APPDATA", "LOCALAPPDATA", "SELF_IMPROVE_ANALYZER")


def _aes_cbc_encrypt_openssl(plain, password):
    key = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), b"saltysalt", 1003, dklen=16)
    return subprocess.check_output(
        ["openssl", "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", (b" " * 16).hex()],
        input=plain,
    )


def _aes256_gcm_encrypt_stdlib(plaintext, key, nonce, aad=b""):
    """Independent reference encryptor using cowork_cloud's AES-256 block & GHASH for cookie round-trips."""
    rks = cowork_cloud._expand_key_256(key)
    h_int = int.from_bytes(cowork_cloud._aes256_encrypt_block(b"\x00" * 16, rks), "big")
    out = bytearray()
    counter = 2
    for i in range(0, len(plaintext), 16):
        ks = cowork_cloud._aes256_encrypt_block(nonce + counter.to_bytes(4, "big"), rks)
        chunk = plaintext[i:i + 16]
        out.extend(chunk[j] ^ ks[j] for j in range(len(chunk)))
        counter += 1
    ct = bytes(out)
    s_block = cowork_cloud._ghash(h_int, aad, ct)
    j0_enc = cowork_cloud._aes256_encrypt_block(nonce + b"\x00\x00\x00\x01", rks)
    tag = bytes(a ^ b for a, b in zip(j0_enc, s_block))
    return ct, tag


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
            APPDATA=str(self.home / "AppData" / "Roaming"),
            LOCALAPPDATA=str(self.home / "AppData" / "Local"),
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

    def test_06_aes256_gcm_nist_sp800_38d_vectors(self):
        # NIST SP 800-38D / McGrew-Viega Test Case 13 (empty plaintext)
        k13 = bytes.fromhex("0000000000000000000000000000000000000000000000000000000000000000")
        iv13 = bytes.fromhex("000000000000000000000000")
        t13 = bytes.fromhex("530f8afbc74536b9a963b4f1c4cb738b")
        self.assertEqual(cowork_cloud.aes256_gcm_decrypt(b"", k13, iv13, t13), b"")

        # Test Case 14 (16-byte all-zero plaintext)
        c14 = bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18")
        t14 = bytes.fromhex("d0d1c8a799996bf0265b98b5d48ab919")
        self.assertEqual(cowork_cloud.aes256_gcm_decrypt(c14, k13, iv13, t14), b"\x00" * 16)

        # Test Case 15 (64-byte plaintext, non-zero key & IV)
        k15 = bytes.fromhex("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308")
        iv15 = bytes.fromhex("cafebabefacedbaddecaf888")
        p15 = bytes.fromhex(
            "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a72"
            "1c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b391aafd255"
        )
        c15 = bytes.fromhex(
            "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa"
            "8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662898015ad"
        )
        t15 = bytes.fromhex("b094dac5d93471bdec1a502270e3cc6c")
        self.assertEqual(cowork_cloud.aes256_gcm_decrypt(c15, k15, iv15, t15), p15)

        # Test Case 16 (60-byte non-block-aligned plaintext + 20-byte AAD)
        aad16 = bytes.fromhex("feedfacedeadbeeffeedfacedeadbeefabaddad2")
        p16 = bytes.fromhex(
            "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a72"
            "1c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39"
        )
        c16 = bytes.fromhex(
            "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa"
            "8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662"
        )
        t16 = bytes.fromhex("76fc6ece0f4e1768cddf8853bb2d551b")
        self.assertEqual(cowork_cloud.aes256_gcm_decrypt(c16, k15, iv15, t16, aad=aad16), p16)

        # Corrupted tag must fail authentication
        bad_tag = bytes([t15[0] ^ 0x01]) + t15[1:]
        with self.assertRaises(cowork_cloud.CloudCoworkError):
            cowork_cloud.aes256_gcm_decrypt(c15, k15, iv15, bad_tag)

    def test_07_windows_cookies_local_state_dpapi_v10_v11_v20(self):
        support = Path(os.environ["APPDATA"]) / "Claude"
        net_dir = support / "Network"
        net_dir.mkdir(parents=True)
        master_key = bytes(range(32))
        wrapped = b"DPAPI" + b"WRAPPED:" + master_key
        (support / "Local State").write_text(
            json.dumps({"os_crypt": {"encrypted_key": base64.b64encode(wrapped).decode("ascii")}}),
            encoding="utf-8",
        )

        def fake_dpapi(blob):
            if blob.startswith(b"WRAPPED:"):
                return blob[len(b"WRAPPED:"):]
            if blob.startswith(b"LEGACY:"):
                return blob[len(b"LEGACY:"):]
            raise AssertionError("Unexpected DPAPI blob")

        db = net_dir / "Cookies"
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE cookies ("
            "host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER, last_access_utc INTEGER)"
        )
        now = 13400000000000000
        nonce1 = b"0123456789ab"
        host = ".claude.ai"
        pt1 = hashlib.sha256(host.encode()).digest() + b"sk-ant-sid01-win-v10"
        ct1, tag1 = _aes256_gcm_encrypt_stdlib(pt1, master_key, nonce1)
        nonce2 = b"abcdefghijkl"
        ct2, tag2 = _aes256_gcm_encrypt_stdlib(b"cf-clear-val", master_key, nonce2)
        rows = [
            (host, "sessionKey", "", b"v10" + nonce1 + ct1 + tag1, now + 10_000, 200),
            (host, "cf_clearance", "", b"v11" + nonce2 + ct2 + tag2, now + 10_000, 150),
            (host, "routingHint", "", b"LEGACY:us-east", 0, 100),
            (host, "lastActiveOrg", "11111111-2222-3333-4444-555555555555", b"", 0, 50),
        ]
        conn.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
        conn.close()

        self.assertEqual(cowork_cloud.cookie_db_path(platform="win32"), db)
        cookies = cowork_cloud.read_desktop_cookies(platform="win32", dpapi_fn=fake_dpapi, now_micros=now)
        self.assertEqual(cookies["sessionKey"], "sk-ant-sid01-win-v10")
        self.assertEqual(cookies["cf_clearance"], "cf-clear-val")
        self.assertEqual(cookies["routingHint"], "us-east")

        # v20 App-Bound Encryption gives actionable error pointing to Export ZIP
        with self.assertRaises(cowork_cloud.CloudCoworkError) as cm:
            cowork_cloud.decrypt_windows_cookie(host, b"v20" + b"\x00" * 40, master_key, dpapi_fn=fake_dpapi)
        self.assertIn("App-Bound Encryption", str(cm.exception))
        self.assertIn("Export data ZIP", str(cm.exception))

        # APPB Local State also gives actionable error
        (support / "Local State").write_text(
            json.dumps({"os_crypt": {"encrypted_key": base64.b64encode(b"APPB1234").decode("ascii")}}),
            encoding="utf-8",
        )
        with self.assertRaises(cowork_cloud.CloudCoworkError) as cm2:
            cowork_cloud._windows_master_key(db_path=db, dpapi_fn=fake_dpapi)
        self.assertIn("App-Bound Encryption", str(cm2.exception))

    def test_08_windows_msix_paths_and_explorer_reveal(self):
        msix_claude = (
            Path(os.environ["LOCALAPPDATA"]) / "Packages" / "Claude_pzs8sxrjxfjjc"
            / "LocalCache" / "Roaming" / "Claude"
        )
        (msix_claude / "Network").mkdir(parents=True)
        msix_cookies = msix_claude / "Network" / "Cookies"
        msix_cookies.write_bytes(b"")
        msix_sessions = msix_claude / "local-agent-mode-sessions"
        msix_sessions.mkdir(parents=True)

        self.assertEqual(cowork_cloud.cookie_db_path(platform="win32"), msix_cookies)
        self.assertIn(msix_sessions, sources.cowork_roots())

        sample = self.tmp / "learned-demo.md"
        sample.write_text("hi", encoding="utf-8")
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(server.subprocess, "Popen") as popen:
            self.assertTrue(server.reveal_in_finder(sample))
            popen.assert_called_once()
            argv = popen.call_args[0][0]
            self.assertEqual(argv[0], "explorer")
            self.assertTrue(argv[1].startswith("/select,"))
            self.assertTrue(argv[1].endswith("learned-demo.md"))


if __name__ == "__main__":
    unittest.main()
