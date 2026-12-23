"""Cloud Cowork transcripts: sync from signed-in Claude Desktop (macOS) or import a Claude data export.

Standard library only (Python 3.8+). Zero third-party packages.

Two paths produce Claude Code-compatible JSONL under `<ledger>/cache/cowork-cloud/`:
1. Automatic macOS sync: reads the signed-in claude.ai session cookies from Claude Desktop's
   local Chromium cookie store (`~/Library/Application Support/Claude/(Network/)Cookies` +
   macOS Keychain `Claude Safe Storage`), then performs read-only, redirect-free GET requests
   to `https://claude.ai/v1/code/sessions?tags=cowork-remote` and `/v1/code/sessions/<id>/events`.
   Cookies are passed to `/usr/bin/curl` over stdin (`-K -`) so they never appear in argv, logs,
   or disk files.
2. Export fallback (any OS): imports a Claude `Export data` ZIP or `conversations.json` file,
   converting conversations into the same Claude Code JSONL format so raven-1 can study them.
"""
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import config

CLAUDE_ORIGIN = "https://claude.ai"
WINDOWS_TO_UNIX_EPOCH_MICROS = 11_644_473_600_000_000
MAX_PAGES = 100
MAX_IMPORT_BYTES = 100 * 1024 * 1024
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
COOKIE_NAMES = (
    "sessionKey",
    "sessionKeyV3",
    "sessionKeyLC",
    "sessionKeyV3LC",
    "__cf_bm",
    "cf_clearance",
    "routingHint",
    "lastActiveOrg",
    "ajs_anonymous_id",
    "anthropic-device-id",
    "activitySessionId",
)
DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class CloudCoworkError(Exception):
    """Actionable failure while reading Desktop credentials or fetching cloud Cowork sessions."""


# --------------------------------------------------------------------------
# Pure-Python AES-128-CBC decryptor (FIPS 197) for macOS Chromium v10 cookies
# --------------------------------------------------------------------------
_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_INV_SBOX = tuple(_INV_SBOX)
_RCON = (0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _gmul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _expand_key_128(key):
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = list(w[i - 1])
        if i % 4 == 0:
            temp = [_SBOX[temp[1]] ^ _RCON[i // 4], _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
        w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
    return [bytes(b for col in w[r * 4:(r + 1) * 4] for b in col) for r in range(11)]


def _aes128_decrypt_block(block, round_keys):
    s = [block[i] ^ round_keys[10][i] for i in range(16)]
    for r in range(9, -1, -1):
        # InvShiftRows + InvSubBytes (column-major state)
        s = [
            _INV_SBOX[s[0]],  _INV_SBOX[s[13]], _INV_SBOX[s[10]], _INV_SBOX[s[7]],
            _INV_SBOX[s[4]],  _INV_SBOX[s[1]],  _INV_SBOX[s[14]], _INV_SBOX[s[11]],
            _INV_SBOX[s[8]],  _INV_SBOX[s[5]],  _INV_SBOX[s[2]],  _INV_SBOX[s[15]],
            _INV_SBOX[s[12]], _INV_SBOX[s[9]],  _INV_SBOX[s[6]],  _INV_SBOX[s[3]],
        ]
        rk = round_keys[r]
        s = [s[i] ^ rk[i] for i in range(16)]
        if r > 0:
            out = [0] * 16
            for c in range(0, 16, 4):
                a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                out[c]     = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
                out[c + 1] = _gmul(a0, 9)  ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
                out[c + 2] = _gmul(a0, 13) ^ _gmul(a1, 9)  ^ _gmul(a2, 14) ^ _gmul(a3, 11)
                out[c + 3] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9)  ^ _gmul(a3, 14)
            s = out
    return bytes(s)


def aes128_cbc_decrypt(ciphertext, key, iv=b" " * 16):
    """Decrypt AES-128-CBC ciphertext and remove PKCS#7 padding."""
    if not ciphertext or len(ciphertext) % 16 != 0:
        raise CloudCoworkError("Claude Desktop cookie ciphertext has invalid length")
    round_keys = _expand_key_128(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(ciphertext), 16):
        block = ciphertext[i:i + 16]
        dec = _aes128_decrypt_block(block, round_keys)
        out.extend(dec[j] ^ prev[j] for j in range(16))
        prev = block
    pad = out[-1]
    if pad < 1 or pad > 16 or any(b != pad for b in out[-pad:]):
        raise CloudCoworkError("Claude Desktop cookie decryption failed (invalid padding)")
    return bytes(out[:-pad])


def decrypt_chromium_cookie(host, encrypted, password):
    """Decrypt a macOS Chromium v10 cookie value (handles DB v24+ SHA-256(host) prefix)."""
    if not isinstance(encrypted, (bytes, bytearray)) or not encrypted.startswith(b"v10"):
        raise CloudCoworkError("Claude Desktop uses an unsupported cookie encryption version")
    key = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), b"saltysalt", 1003, dklen=16)
    plain = aes128_cbc_decrypt(bytes(encrypted[3:]), key, iv=b" " * 16)
    digest = hashlib.sha256(host.encode("utf-8")).digest()
    if plain.startswith(digest):
        plain = plain[len(digest):]
    try:
        return plain.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CloudCoworkError("Decrypted cookie for %s is not UTF-8" % host) from e


# --------------------------------------------------------------------------
# Local cache layout
# --------------------------------------------------------------------------
def cache_dir():
    return config.home() / "cache" / "cowork-cloud"


def exports_dir():
    return cache_dir() / "exports"


def _index_path():
    return cache_dir() / "index.json"


def load_index():
    p = _index_path()
    if not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_index(index):
    p = _index_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(p))


def cached_files():
    d = cache_dir()
    if not d.is_dir():
        return []
    return sorted(d.rglob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)


def title_for(stem):
    entry = load_index().get(stem)
    return (entry.get("title") or None) if isinstance(entry, dict) else None


# --------------------------------------------------------------------------
# macOS Claude Desktop cookie store
# --------------------------------------------------------------------------
def desktop_support_dir():
    return Path("~/Library/Application Support/Claude").expanduser()


def cookie_db_path():
    support = desktop_support_dir()
    for rel in ("Cookies", os.path.join("Network", "Cookies")):
        p = support / rel
        if p.is_file():
            return p
    return None


def _chromium_now_micros():
    return int(time.time() * 1_000_000) + WINDOWS_TO_UNIX_EPOCH_MICROS


def _validate_cookie_value(name, value):
    if not value or any(ord(c) < 0x20 or ord(c) == 0x7F or c == ";" for c in value):
        raise CloudCoworkError("Claude Desktop cookie %r contains invalid characters" % name)
    return value


def _keychain_password():
    if sys.platform != "darwin":
        raise CloudCoworkError("Automatic cloud Cowork sync currently supports macOS Claude Desktop. "
                               "On other platforms, import a Claude data export ZIP on the setup page.")
    for args in (
        ["/usr/bin/security", "find-generic-password", "-w", "-s", "Claude Safe Storage", "-a", "Claude"],
        ["/usr/bin/security", "find-generic-password", "-w", "-s", "Claude Safe Storage"],
    ):
        try:
            proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
        except OSError as e:
            raise CloudCoworkError("Could not query macOS Keychain: %s" % e) from e
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.rstrip("\r\n")
    raise CloudCoworkError(
        "macOS Keychain did not expose 'Claude Safe Storage'. Open and sign in to Claude Desktop, "
        "allow Keychain access if prompted, and try again."
    )


def read_desktop_cookies(db_path=None, password_fn=None, now_micros=None):
    """Read current claude.ai cookies from Claude Desktop's SQLite store."""
    src = Path(db_path) if db_path else cookie_db_path()
    if not src or not src.is_file():
        raise CloudCoworkError("Claude Desktop cookie database was not found. Sign in to Claude Desktop on macOS first.")
    tmp_dir = Path(tempfile.mkdtemp(prefix="si-claude-cookies-"))
    try:
        os.chmod(str(tmp_dir), 0o700)
        dst = tmp_dir / "Cookies"
        shutil.copy2(str(src), str(dst))
        for suffix in ("-wal", "-shm"):
            side = Path(str(src) + suffix)
            if side.is_file():
                try:
                    shutil.copy2(str(side), str(tmp_dir / ("Cookies" + suffix)))
                except OSError:
                    pass
        conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(str(dst)), uri=True)
        try:
            placeholders = ", ".join("?" for _ in COOKIE_NAMES)
            rows = conn.execute(
                "SELECT host_key, name, value, encrypted_value, expires_utc FROM cookies "
                "WHERE host_key LIKE '%claude.ai%' AND name IN (" + placeholders + ") "
                "ORDER BY last_access_utc DESC",
                COOKIE_NAMES,
            ).fetchall()
        except sqlite3.Error as e:
            raise CloudCoworkError("Could not read Claude Desktop cookies: %s" % e) from e
        finally:
            conn.close()
    finally:
        shutil.rmtree(str(tmp_dir), ignore_errors=True)

    now = _chromium_now_micros() if now_micros is None else now_micros
    current = [r for r in rows if r[4] == 0 or r[4] > now]
    needs_key = any((not r[2]) and bool(r[3]) for r in current)
    password = (password_fn or _keychain_password)() if needs_key else None

    cookies = {}
    for host, name, val, enc, _ in current:
        if name in cookies:
            continue
        if val:
            plain = val
        elif enc and password is not None:
            plain = decrypt_chromium_cookie(host, bytes(enc), password)
        else:
            continue
        cookies[name] = _validate_cookie_value(name, plain)

    if not cookies.get("sessionKey") and cookies.get("sessionKeyV3"):
        cookies["sessionKey"] = cookies["sessionKeyV3"]
    if not cookies.get("sessionKey"):
        raise CloudCoworkError("Claude Desktop has no active claude.ai session cookie. Sign in to Claude Desktop and retry.")
    return cookies


# --------------------------------------------------------------------------
# Fixed-origin, redirect-free read-only GET client for https://claude.ai
# --------------------------------------------------------------------------
# Cloudflare in front of claude.ai rejects plain /usr/bin/curl and Python urllib
# TLS fingerprints with HTTP 403 (cf-mitigated: challenge). We prefer a real
# Chrome TLS/HTTP2 profile via curl_cffi (in-process or a single persistent
# `uv run --with curl-cffi` worker), then macOS native NSURLSession, then curl.
_UV_WORKER_CODE = (
    "import json, sys\n"
    "from curl_cffi import requests\n"
    "sess = requests.Session(impersonate='chrome')\n"
    "for line in sys.stdin:\n"
    "    line = line.strip()\n"
    "    if not line:\n"
    "        continue\n"
    "    req = json.loads(line)\n"
    "    hdrs = dict(req.get('headers') or {})\n"
    "    if req.get('cookie'):\n"
    "        hdrs['Cookie'] = req['cookie']\n"
    "    try:\n"
    "        r = sess.get(req['url'], headers=hdrs, allow_redirects=False, timeout=req.get('timeout', 30))\n"
    "        resp_hdrs = {k.lower(): v for k, v in r.headers.items()}\n"
    "        out = {'status': r.status_code, 'headers': resp_hdrs, 'body': r.text}\n"
    "    except Exception as e:\n"
    "        out = {'error': str(e)}\n"
    "    sys.stdout.write(json.dumps(out) + '\\n')\n"
    "    sys.stdout.flush()\n"
)

_JXA_FETCH_CODE = r"""
ObjC.import('Foundation');
ObjC.import('stdlib');
function readStdin() {
  var data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
  return ObjC.unwrap($.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding));
}
ObjC.registerSubclass({
  name: 'SINoRedirectDelegate',
  protocols: ['NSURLSessionTaskDelegate'],
  methods: {
    'URLSession:task:willPerformHTTPRedirection:newRequest:completionHandler:': {
      types: ['void', ['id', 'id', 'id', 'id', 'id']],
      implementation: function(s, t, r, req, cb) { cb(null); }
    }
  }
});
function run() {
  var req = JSON.parse(readStdin());
  var nsUrl = $.NSURL.URLWithString($(req.url));
  var urlReq = $.NSMutableURLRequest.requestWithURL(nsUrl);
  urlReq.HTTPMethod = $('GET');
  urlReq.timeoutInterval = req.timeout || 30;
  var hdrs = req.headers || {};
  for (var k in hdrs) {
    urlReq.setValueForHTTPHeaderField($(String(hdrs[k])), $(String(k)));
  }
  if (req.cookie) {
    urlReq.setValueForHTTPHeaderField($(String(req.cookie)), $('Cookie'));
  }
  var cfg = $.NSURLSessionConfiguration.ephemeralSessionConfiguration;
  cfg.HTTPCookieAcceptPolicy = $.NSHTTPCookieAcceptPolicyNever;
  cfg.HTTPShouldSetCookies = false;
  var del = $.SINoRedirectDelegate.alloc.init;
  var session = $.NSURLSession.sessionWithConfigurationDelegateDelegateQueue(cfg, del, null);
  var sem = $.dispatch_semaphore_create(0);
  var out = {error: 'timeout'};
  var task = session.dataTaskWithRequestCompletionHandler(urlReq, function(data, resp, err) {
    if (err && !err.isNil()) {
      out = {error: ObjC.unwrap(err.localizedDescription)};
    } else if (resp && !resp.isNil()) {
      var http = ObjC.castRefToObject(resp);
      var status = Number(http.statusCode);
      var rawHdrs = ObjC.deepUnwrap(http.allHeaderFields) || {};
      var lower = {};
      for (var hk in rawHdrs) lower[String(hk).toLowerCase()] = String(rawHdrs[hk]);
      var bodyStr = '';
      if (data && !data.isNil()) {
        var s = $.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding);
        if (s && !s.isNil()) bodyStr = ObjC.unwrap(s);
      }
      out = {status: status, headers: lower, body: bodyStr};
    }
    $.dispatch_semaphore_signal(sem);
  });
  task.resume;
  $.dispatch_semaphore_wait(sem, $.dispatch_time(0, (req.timeout || 30) * 1e9));
  session.invalidateAndCancel;
  return JSON.stringify(out);
}
"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _curl_escape(s):
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "")


def _find_uv():
    found = shutil.which("uv")
    if found:
        return found
    for cand in (
        Path("~/.local/bin/uv").expanduser(),
        Path("~/.cargo/bin/uv").expanduser(),
        Path("/opt/homebrew/bin/uv"),
        Path("/usr/local/bin/uv"),
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def _parse_curl_http_response(raw_bytes):
    """Parse `curl -i` output into (status, lower_headers_dict, body_str)."""
    text = raw_bytes.decode("utf-8", errors="replace")
    sep = "\r\n\r\n" if "\r\n\r\n" in text else "\n\n"
    head, found, body = text.partition(sep)
    if not found:
        raise CloudCoworkError("Unexpected response from claude.ai")
    lines = head.splitlines()
    if not lines or not lines[0].startswith("HTTP/"):
        raise CloudCoworkError("Invalid HTTP status from claude.ai")
    parts = lines[0].split()
    try:
        status = int(parts[1])
    except (IndexError, ValueError) as e:
        raise CloudCoworkError("Invalid HTTP status from claude.ai") from e
    hdrs = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    return status, hdrs, body


def _safe_server_message(headers, body):
    ctype = (headers.get("content-type") or "").lower()
    if "application/json" not in ctype:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    for cand in (err.get("message"), data.get("message"), err.get("type"), data.get("type")):
        if isinstance(cand, str) and cand.strip() and len(cand) <= 200:
            return cand.strip()
    return None


def _raise_http_error(url, status, headers, body, transport_name):
    path = urllib.parse.urlparse(url).path
    cf_mitigated = bool(headers.get("cf-mitigated")) or "Just a moment..." in (body or "")[:2048]
    if status == 401:
        raise CloudCoworkError(
            "claude.ai rejected the Desktop session (HTTP 401). Sign in again in Claude Desktop and retry."
        )
    if status == 403 and cf_mitigated:
        raise CloudCoworkError(
            "Cloudflare challenged the request to claude.ai (HTTP 403 via %s). "
            "Install uv (https://docs.astral.sh/uv/) or run `pip3 install --user curl-cffi` so cloud sync "
            "uses a Chrome TLS profile, or import a Claude Export data ZIP on the setup page." % transport_name
        )
    if status == 403:
        msg = _safe_server_message(headers, body)
        suffix = (": " + msg) if msg else ""
        raise CloudCoworkError(
            "claude.ai refused the authenticated read (HTTP 403 via %s%s). Open Claude Desktop to refresh "
            "your session, or import a Claude Export data ZIP on the setup page." % (transport_name, suffix)
        )
    msg = _safe_server_message(headers, body)
    suffix = (": " + msg) if msg else ""
    raise CloudCoworkError("claude.ai returned HTTP %d for %s%s" % (status, path, suffix))


class _BrowserTransport:
    """Redirect-free GET transport for https://claude.ai with Chrome TLS emulation."""

    def __init__(self):
        self.name = "curl"
        self._cffi_session = None
        self._uv_proc = None
        self._start_preferred()

    def _start_preferred(self):
        try:
            from curl_cffi import requests as cffi_requests  # type: ignore
            self._cffi_session = cffi_requests.Session(impersonate="chrome")
            self.name = "curl_cffi"
            return
        except Exception:  # noqa: BLE001
            pass

        uv_bin = _find_uv()
        if uv_bin:
            try:
                proc = subprocess.Popen(
                    [uv_bin, "run", "--quiet", "--with", "curl-cffi", "python3", "-u", "-c", _UV_WORKER_CODE],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                self._uv_proc = proc
                self.name = "uv+curl_cffi"
                return
            except OSError:
                pass

        if sys.platform == "darwin" and os.path.isfile("/usr/bin/osascript"):
            self.name = "macos-nsurlsession"
            return

        if os.path.isfile("/usr/bin/curl") or shutil.which("curl"):
            self.name = "curl"
        else:
            self.name = "urllib"

    def close(self):
        if self._cffi_session is not None:
            try:
                self._cffi_session.close()
            except Exception:  # noqa: BLE001
                pass
            self._cffi_session = None
        if self._uv_proc is not None:
            try:
                if self._uv_proc.stdin:
                    self._uv_proc.stdin.close()
                self._uv_proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    self._uv_proc.kill()
                except OSError:
                    pass
            self._uv_proc = None

    def _raw_get_uv(self, url, headers, cookie_header, timeout):
        proc = self._uv_proc
        if proc is None or proc.poll() is not None:
            return None
        payload = json.dumps({"url": url, "headers": headers, "cookie": cookie_header, "timeout": timeout})
        try:
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
        except OSError:
            return None
        if not line:
            return None
        try:
            res = json.loads(line)
        except ValueError:
            return None
        if "error" in res:
            raise CloudCoworkError("Request to claude.ai failed: %s" % res["error"])
        return int(res["status"]), dict(res.get("headers") or {}), str(res.get("body") or "")

    def _raw_get_jxa(self, url, headers, cookie_header, timeout):
        payload = json.dumps({"url": url, "headers": headers, "cookie": cookie_header, "timeout": timeout})
        proc = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _JXA_FETCH_CODE],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=timeout + 10,
        )
        if proc.returncode != 0:
            return None
        raw = proc.stdout.decode("utf-8", errors="replace").strip()
        try:
            res = json.loads(raw)
        except ValueError:
            return None
        if "error" in res:
            raise CloudCoworkError("Request to claude.ai failed: %s" % res["error"])
        return int(res["status"]), dict(res.get("headers") or {}), str(res.get("body") or "")

    def _raw_get_curl(self, url, headers, cookie_header, timeout):
        curl_bin = "/usr/bin/curl" if os.path.isfile("/usr/bin/curl") else shutil.which("curl")
        if not curl_bin:
            return self._raw_get_urllib(url, headers, cookie_header, timeout)
        lines = [
            "silent",
            "show-error",
            "include",
            "http2",
            "max-redirs = 0",
            "connect-timeout = 15",
            "max-time = %d" % int(timeout),
            'url = "%s"' % _curl_escape(url),
            'header = "User-Agent: %s"' % _curl_escape(DEFAULT_UA),
            'header = "Cookie: %s"' % _curl_escape(cookie_header),
        ]
        for k, v in headers.items():
            lines.append('header = "%s: %s"' % (_curl_escape(k), _curl_escape(v)))
        proc = subprocess.run(
            [curl_bin, "-K", "-"],
            input=("\n".join(lines) + "\n").encode("utf-8"),
            capture_output=True,
            timeout=timeout + 5,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise CloudCoworkError("Request to claude.ai failed: %s" % (err or "curl exit %d" % proc.returncode))
        return _parse_curl_http_response(proc.stdout)

    def _raw_get_urllib(self, url, headers, cookie_header, timeout):
        req = urllib.request.Request(url, method="GET")
        req.add_header("User-Agent", DEFAULT_UA)
        req.add_header("Cookie", cookie_header)
        for k, v in headers.items():
            req.add_header(k, v)
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=timeout) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, hdrs, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            hdrs = {k.lower(): v for k, v in e.headers.items()} if e.headers else {}
            return e.code, hdrs, e.read().decode("utf-8", errors="replace")
        except OSError as e:
            raise CloudCoworkError("Could not reach claude.ai: %s" % e) from e

    def get_raw(self, url, headers, cookie_header, timeout=30):
        if not url.startswith(CLAUDE_ORIGIN + "/"):
            raise CloudCoworkError("Refusing non-claude.ai request URL")
        if self._cffi_session is not None:
            hdrs = dict(headers)
            hdrs["Cookie"] = cookie_header
            try:
                r = self._cffi_session.get(url, headers=hdrs, allow_redirects=False, timeout=timeout)
            except Exception as e:  # noqa: BLE001
                raise CloudCoworkError("Could not reach claude.ai: %s" % e) from e
            return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.text
        if self._uv_proc is not None:
            got = self._raw_get_uv(url, headers, cookie_header, timeout)
            if got is not None:
                return got
            # uv worker failed (e.g. offline first run); fall back cleanly
            self.close()
            self.name = "macos-nsurlsession" if (sys.platform == "darwin" and os.path.isfile("/usr/bin/osascript")) else "curl"
        if self.name == "macos-nsurlsession":
            got = self._raw_get_jxa(url, headers, cookie_header, timeout)
            if got is not None:
                return got
            self.name = "curl"
        return self._raw_get_curl(url, headers, cookie_header, timeout)

    def get_json(self, url, headers, cookie_header, timeout=30):
        hdrs = {"Accept": "application/json"}
        hdrs.update(headers)
        status, resp_hdrs, body = self.get_raw(url, hdrs, cookie_header, timeout=timeout)
        if status < 200 or status >= 300:
            _raise_http_error(url, status, resp_hdrs, body, self.name)
        try:
            return json.loads(body)
        except ValueError as e:
            raise CloudCoworkError("claude.ai returned non-JSON response for %s" % urllib.parse.urlparse(url).path) from e


def _http_get_json(url, headers, cookie_header, timeout=30):
    transport = _BrowserTransport()
    try:
        return transport.get_json(url, headers, cookie_header, timeout=timeout)
    finally:
        transport.close()


def _extract_client_metadata(html):
    """Extract data-version / data-git-hash / data-build-timestamp from claude.ai /new app shell."""
    out = {}
    for attr, header_name in (
        ("version", "anthropic-client-version"),
        ("git-hash", "anthropic-client-sha"),
        ("build-timestamp", "anthropic-client-build"),
    ):
        m = re.search(r'data-%s=["\']([^"\']+)["\']' % re.escape(attr), html or "")
        if m:
            out[header_name] = m.group(1)
    return out if len(out) == 3 else {}


def _fetch_client_metadata(transport, cookies):
    """Best-effort fetch of claude.ai app-shell metadata headers (matches Claude Desktop)."""
    hdrs = _base_headers(cookies)
    hdrs["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    try:
        status, _, body = transport.get_raw(CLAUDE_ORIGIN + "/new", hdrs, _cookie_header(cookies), timeout=15)
    except CloudCoworkError:
        return {}
    if 200 <= status < 300:
        return _extract_client_metadata(body)
    return {}


def _cookie_header(cookies, session_only=False):
    names = ("sessionKey", "sessionKeyV3", "sessionKeyLC", "sessionKeyV3LC") if session_only else COOKIE_NAMES
    return "; ".join("%s=%s" % (n, cookies[n]) for n in names if cookies.get(n))


def _base_headers(cookies, client_meta=None):
    h = {"anthropic-client-platform": "web_claude_ai"}
    if cookies.get("ajs_anonymous_id"):
        h["anthropic-anonymous-id"] = cookies["ajs_anonymous_id"]
    if cookies.get("anthropic-device-id"):
        h["anthropic-device-id"] = cookies["anthropic-device-id"]
    if cookies.get("activitySessionId"):
        h["x-activity-session-id"] = cookies["activitySessionId"]
    if client_meta:
        h.update(client_meta)
    return h


def _code_headers(cookies, org_uuid, client_meta=None):
    h = _base_headers(cookies, client_meta=client_meta)
    h.update({
        "anthropic-version": "2023-06-01",
        "anthropic-beta": "ccr-byoc-2025-07-29",
        "anthropic-client-feature": "ccr",
        "x-organization-uuid": org_uuid,
    })
    return h


def _resolve_org_uuid(cookies, get_json, client_meta=None):
    candidate = (cookies.get("lastActiveOrg") or "").strip()
    if UUID_RE.match(candidate):
        return candidate
    orgs = get_json(CLAUDE_ORIGIN + "/api/organizations", _base_headers(cookies, client_meta=client_meta),
                    _cookie_header(cookies))
    if isinstance(orgs, list):
        for org in orgs:
            if isinstance(org, dict):
                uid = str(org.get("uuid") or "").strip()
                if UUID_RE.match(uid):
                    return uid
    raise CloudCoworkError("Could not determine Claude organization UUID from Desktop session.")


def _paginate(path_template, headers, cookie_hdr, get_json, max_pages=MAX_PAGES):
    items = []
    cursor = None
    seen = set()
    for _ in range(max_pages):
        url = CLAUDE_ORIGIN + path_template
        if cursor:
            sep = "&" if "?" in url else "?"
            url += sep + "cursor=" + urllib.parse.quote(str(cursor), safe="")
        data = get_json(url, headers, cookie_hdr)
        if not isinstance(data, dict):
            break
        rows = data.get("data")
        if isinstance(rows, list):
            items.extend(rows)
        nxt = data.get("next_cursor") or data.get("last_id") if data.get("has_more") else data.get("next_cursor")
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
        cursor = nxt
    return items


def _iso_to_epoch(s):
    if not s:
        return None
    try:
        t = s.replace("Z", "+00:00")
        t = re.sub(r"(\.\d{6})\d+", r"\1", t)
        dt = datetime.fromisoformat(t)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _events_to_jsonl_lines(session_id, events):
    """Filter /v1/code/sessions/<id>/events into Claude Code JSONL records."""
    lines = []
    seen_ids = set()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ev_id = ev.get("event_id") or ev.get("id")
        if ev_id:
            if ev_id in seen_ids:
                continue
            seen_ids.add(ev_id)
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else ev
        if not isinstance(payload, dict):
            continue
        ptype = payload.get("type")
        if ptype not in ("user", "assistant"):
            continue
        if payload.get("parent_tool_use_id") is not None:
            continue
        rec = dict(payload)
        if not rec.get("uuid") and ev_id:
            rec["uuid"] = str(ev_id)
        if not rec.get("timestamp") and ev.get("created_at"):
            rec["timestamp"] = ev["created_at"]
        rec.setdefault("sessionId", session_id)
        lines.append(json.dumps(rec, ensure_ascii=False))
    return lines


def sync(limit=None, cookies=None, get_json=None, db_path=None, password_fn=None):
    """Sync cloud Cowork sessions from Claude Desktop into `<ledger>/cache/cowork-cloud/`.

    Returns dict: {"synced": int, "updated": int, "unchanged": int, "total": int, "skipped_empty": int}.
    """
    creds = cookies if cookies is not None else read_desktop_cookies(db_path=db_path, password_fn=password_fn)
    transport = None if get_json is not None else _BrowserTransport()
    try:
        fetch = get_json if get_json is not None else transport.get_json
        client_meta = _fetch_client_metadata(transport, creds) if transport is not None else {}
        org_uuid = _resolve_org_uuid(creds, fetch, client_meta=client_meta)
        headers = _code_headers(creds, org_uuid, client_meta=client_meta)
        cookie_hdr = _cookie_header(creds)

        sessions = _paginate("/v1/code/sessions?tags=cowork-remote&limit=200", headers, cookie_hdr, fetch)
        cowork_sessions = []
        for s in sessions:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or "")
            tags = s.get("tags") or []
            if not SESSION_ID_RE.match(sid):
                continue
            if isinstance(tags, list) and tags and "cowork-remote" not in tags:
                continue
            cowork_sessions.append(s)
        if limit is not None and limit > 0:
            cowork_sessions = cowork_sessions[:limit]

        out_dir = cache_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        index = load_index()
        synced = updated = unchanged = skipped_empty = 0

        for s in cowork_sessions:
            sid = str(s["id"])
            stamp = str(s.get("last_event_at") or s.get("updated_at") or s.get("created_at") or "")
            target = out_dir / (sid + ".jsonl")
            prev = index.get(sid) if isinstance(index.get(sid), dict) else None
            if prev and prev.get("stamp") == stamp and target.is_file():
                unchanged += 1
                continue

            events = _paginate(
                "/v1/code/sessions/%s/events?limit=500&sort_order=asc" % urllib.parse.quote(sid, safe=""),
                headers,
                cookie_hdr,
                fetch,
            )
            lines = _events_to_jsonl_lines(sid, events)
            if not lines:
                skipped_empty += 1
                continue
            tmp = target.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(target))
            ts = _iso_to_epoch(s.get("last_event_at") or s.get("updated_at") or s.get("created_at"))
            if ts:
                try:
                    os.utime(str(target), (ts, ts))
                except OSError:
                    pass
            if prev:
                updated += 1
            else:
                synced += 1
            index[sid] = {
                "id": sid,
                "title": s.get("title") or "",
                "created_at": s.get("created_at"),
                "updated_at": s.get("updated_at") or s.get("last_event_at"),
                "stamp": stamp,
                "origin": "cowork-cloud",
            }

        save_index(index)
        return {
            "synced": synced,
            "updated": updated,
            "unchanged": unchanged,
            "skipped_empty": skipped_empty,
            "total": len(cached_files()),
        }
    finally:
        if transport is not None:
            transport.close()


# --------------------------------------------------------------------------
# Fallback: Claude Data Export (conversations.json or .zip)
# --------------------------------------------------------------------------
def _export_message_content(msg):
    """Convert a claude.ai exported chat_message into Claude Code message content."""
    blocks = []
    content = msg.get("content")
    if isinstance(content, list):
        for b in content:
            if not isinstance(b, dict):
                continue
            btype = b.get("type")
            if btype == "text" and b.get("text"):
                blocks.append({"type": "text", "text": str(b["text"])})
            elif btype == "thinking" and b.get("thinking"):
                blocks.append({"type": "thinking", "thinking": str(b["thinking"])})
            elif btype == "tool_use":
                blocks.append({
                    "type": "tool_use",
                    "id": b.get("id") or "",
                    "name": b.get("name") or "tool",
                    "input": b.get("input") if isinstance(b.get("input"), dict) else {},
                })
            elif btype == "tool_result":
                blocks.append({
                    "type": "tool_result",
                    "tool_use_id": b.get("tool_use_id") or "",
                    "content": b.get("content") or b.get("text") or "",
                })
    if not blocks and msg.get("text"):
        return str(msg["text"])
    if len(blocks) == 1 and blocks[0].get("type") == "text":
        return blocks[0]["text"]
    return blocks or ""


def _parse_export_conversations(raw_bytes):
    if len(raw_bytes) > MAX_IMPORT_BYTES:
        raise CloudCoworkError("Export file exceeds %d MB limit." % (MAX_IMPORT_BYTES // (1024 * 1024)))
    if zipfile.is_zipfile(io.BytesIO(raw_bytes)):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            infos = [i for i in zf.infolist()
                     if i.filename.endswith("conversations.json") and not i.filename.startswith("__MACOSX/")]
            if not infos:
                raise CloudCoworkError("ZIP archive does not contain conversations.json.")
            if infos[0].file_size > MAX_IMPORT_BYTES:
                raise CloudCoworkError("conversations.json exceeds %d MB limit." % (MAX_IMPORT_BYTES // (1024 * 1024)))
            data = zf.read(infos[0])
    else:
        data = raw_bytes
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise CloudCoworkError("Could not parse conversations.json: %s" % e) from e
    if isinstance(parsed, dict) and isinstance(parsed.get("conversations"), list):
        return parsed["conversations"]
    if not isinstance(parsed, list):
        raise CloudCoworkError("conversations.json must contain a JSON array of conversations.")
    return parsed


def import_export_bytes(raw_bytes):
    """Import conversations from a Claude data export ZIP or conversations.json bytes."""
    conversations = _parse_export_conversations(raw_bytes)
    out_dir = exports_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    index = load_index()
    imported = skipped = 0

    for conv in conversations:
        if not isinstance(conv, dict):
            continue
        cid = str(conv.get("uuid") or conv.get("id") or "")
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "", cid)[:80]
        if not safe_id:
            continue
        msgs = conv.get("chat_messages") or []
        if not isinstance(msgs, list) or not msgs:
            skipped += 1
            continue
        lines = []
        for idx, m in enumerate(msgs):
            if not isinstance(m, dict):
                continue
            sender = (m.get("sender") or m.get("role") or "").lower()
            role = "user" if sender in ("human", "user") else ("assistant" if sender == "assistant" else None)
            if not role:
                continue
            content = _export_message_content(m)
            if not content:
                continue
            rec = {
                "type": role,
                "uuid": str(m.get("uuid") or ("%s-%d" % (safe_id, idx))),
                "sessionId": safe_id,
                "timestamp": m.get("created_at") or m.get("updated_at") or conv.get("created_at"),
                "message": {"role": role, "content": content},
            }
            lines.append(json.dumps(rec, ensure_ascii=False))
        if not lines:
            skipped += 1
            continue
        target = out_dir / (safe_id + ".jsonl")
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ts = _iso_to_epoch(conv.get("updated_at") or conv.get("created_at"))
        if ts:
            try:
                os.utime(str(target), (ts, ts))
            except OSError:
                pass
        index[safe_id] = {
            "id": safe_id,
            "title": conv.get("name") or conv.get("title") or "",
            "created_at": conv.get("created_at"),
            "updated_at": conv.get("updated_at"),
            "origin": "claude-export",
        }
        imported += 1

    save_index(index)
    return {"imported": imported, "skipped": skipped, "total": len(cached_files())}


def import_export_path(path):
    p = Path(path).expanduser()
    if not p.is_file():
        raise CloudCoworkError("File not found: %s" % p)
    return import_export_bytes(p.read_bytes())


def status():
    """Fast, prompt-free status check (never triggers a macOS Keychain prompt)."""
    db = cookie_db_path()
    files = cached_files()
    return {
        "platform": sys.platform,
        "desktop_cookies_present": bool(db),
        "desktop_cookies_path": str(db) if db else None,
        "cached_sessions": len(files),
        "cache_dir": str(cache_dir()),
        "auto_sync_supported": sys.platform == "darwin" and bool(db),
    }
