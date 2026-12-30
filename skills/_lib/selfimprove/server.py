"""A tiny private page server so the user can edit learned skills from the page.

- Listens on 127.0.0.1 only, on a random port, and stops after 30 idle minutes.
- Every request needs a random token (GET: ?t=..., POST: X-Token header).
- Host must be 127.0.0.1:<port> or localhost:<port> (blocks DNS rebinding); a POST must be
  JSON, at most 100 KB, and from this page's own origin if the browser sends one.
- It serves the page and three actions: save the text of a draft or an installed skill, show
  the skill's export file in Finder (for uploading to the Claude app), and record whether the
  skill is in the user's Claude account. There is no approve or reject endpoint: approval stays
  a phrase the user gives their agent.
"""
import base64
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config, cowork_cloud, ledger, skillstore, sources

IDLE_SECONDS = 30 * 60
MAX_BODY = 100 * 1024
MAX_IMPORT_BODY = 64 * 1024 * 1024
API_PATH = re.compile(r"^/api/skills/([a-z0-9][a-z0-9-]{1,50})/(save|reveal|account)$")
SETUP_API_PATH = re.compile(r"^/api/setup/(status|key|sync-cloud|import)$")


def state_file():
    return config.home() / "ui" / "server.json"


def _url(port, token, path="/"):
    return "http://127.0.0.1:%d%s?t=%s" % (port, path, token)


def setup_status():
    """Current key & source counts for the local setup page (never includes any secret)."""
    creds = config.raven_credentials()
    valid = bool(creds["key"] and not creds["problem"])
    or_key, _ = config.openrouter_key()
    ls_key, _ = config.langsmith_key()
    src_counts = {s: len(sources.list_files(s)) for s in sources.SOURCES}
    key_source = None
    if valid:
        if creds["where"] == "environment":
            key_source = "environment"
        else:
            key_source = "langsmith.key" if creds["provider"] == "langsmith" else "openrouter.key"
    return {
        "key_configured": valid,
        "key_provider": creds["provider"] if valid else None,
        "key_source": key_source,
        "openrouter_configured": bool(or_key and not config.key_problem(or_key)),
        "langsmith_configured": bool(ls_key and not config.langsmith_key_problem(ls_key)),
        "langsmith_workspace_id": config.langsmith_workspace_id() or "",
        "sources": src_counts,
        "cowork_cloud": cowork_cloud.status(),
    }


def setup_page_html(token):
    data = {"token": token, "status": setup_status()}
    s = json.dumps(data, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "\\u003c!--")
    return config.UI_SETUP_TEMPLATE.read_text(encoding="utf-8").replace("__SETUP_JSON__", s, 1)


def handle_setup_action(action, payload):
    if not isinstance(payload, dict):
        return 400, {"ok": False, "message": "Expected a JSON object."}
    if action == "status":
        return 200, {"ok": True, "status": setup_status()}
    if action == "key":
        raw = payload.get("key")
        provider = payload.get("provider")
        workspace_id = payload.get("workspace_id")
        if not isinstance(raw, str):
            return 400, {"ok": False, "message": "Paste your OpenRouter or LangSmith API key as text."}
        if provider is not None and not isinstance(provider, str):
            return 400, {"ok": False, "message": "provider must be 'openrouter', 'langsmith', or 'auto'."}
        if workspace_id is not None and not isinstance(workspace_id, str):
            return 400, {"ok": False, "message": "workspace_id must be text."}
        try:
            saved_provider, _ = config.save_api_key(raw, provider=provider, workspace_id=workspace_id)
        except ValueError as e:
            return 400, {"ok": False, "message": "That doesn't look like a valid API key: %s." % e}
        except OSError as e:
            return 500, {"ok": False, "message": "Could not write key file: %s" % e}
        label = "LangSmith" if saved_provider == "langsmith" else "OpenRouter"
        return 200, {
            "ok": True,
            "provider": saved_provider,
            "message": "Saved your %s key privately (0600). Return to your agent and continue." % label,
            "status": setup_status(),
        }
    if action == "sync-cloud":
        try:
            res = cowork_cloud.sync()
        except cowork_cloud.CloudCoworkError as e:
            return 400, {"ok": False, "message": str(e), "status": setup_status()}
        msg = "Synced cloud Cowork: %d new, %d updated, %d unchanged (%d total cached)." % (
            res["synced"], res["updated"], res["unchanged"], res["total"]
        )
        return 200, {"ok": True, "message": msg, "result": res, "status": setup_status()}
    if action == "import":
        try:
            raw_b64 = payload.get("data_base64")
            if not isinstance(raw_b64, str) or not raw_b64.strip():
                return 400, {"ok": False, "message": "Provide a Claude export file (.zip or conversations.json)."}
            raw = base64.b64decode(raw_b64.encode("ascii"), validate=True)
            res = cowork_cloud.import_export_bytes(raw)
        except (ValueError, cowork_cloud.CloudCoworkError) as e:
            return 400, {"ok": False, "message": str(e), "status": setup_status()}
        msg = "Imported %d conversation(s) (%d skipped, %d total cached)." % (
            res["imported"], res["skipped"], res["total"]
        )
        return 200, {"ok": True, "message": msg, "result": res, "status": setup_status()}
    return 404, {"ok": False, "message": "Not found"}


# --------------------------------------------------------------------------
# Saving skill text
# --------------------------------------------------------------------------
class SaveError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


YAML_SPECIAL = re.compile(r"(^[-?:,\[\]{}#&*!|>'\"%@`\s])|(: )|( #)|(\s$)")


def _yaml_value(s):
    return json.dumps(s, ensure_ascii=False) if YAML_SPECIAL.search(s) else s


def _other_frontmatter(text):
    """Frontmatter lines other than name/description (with their indented continuations)."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text or "", re.S)
    if not m:
        return []
    keep, skipping = [], False
    for line in m.group(1).splitlines():
        if line and not line[0].isspace():
            key = line.split(":", 1)[0].strip()
            skipping = key in ("name", "description")
        if not skipping:
            keep.append(line)
    return keep


def assemble(name, description, body, old_text=""):
    lines = ["---", "name: %s" % name, "description: %s" % _yaml_value(description)]
    lines += _other_frontmatter(old_text)
    lines.append("---")
    return "\n".join(lines) + "\n\n" + body + "\n"


def _clean(payload):
    if not isinstance(payload, dict):
        raise SaveError(400, "Expected a JSON object.")
    part = payload.get("part")
    if part not in ("draft", "installed"):
        raise SaveError(400, "part must be 'draft' or 'installed'.")
    desc, body = payload.get("description"), payload.get("body")
    if not isinstance(desc, str) or not isinstance(body, str):
        raise SaveError(400, "description and body must be text.")
    if "\n" in desc or "\r" in desc:
        raise SaveError(400, "“When it applies” must be a single line.")
    desc = desc.strip()
    if not desc:
        raise SaveError(400, "“When it applies” can’t be empty.")
    if len(desc) > 1024:
        raise SaveError(400, "“When it applies” is too long. Keep it to one or two sentences.")
    body = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not body:
        raise SaveError(400, "The instructions can’t be empty.")
    return part, desc, body


def save_skill(slug, payload):
    """Returns (http_status, response_dict)."""
    try:
        part, desc, body = _clean(payload)
        if not skillstore.SLUG.match(slug) or not (skillstore.skill_dir(slug) / "meta.json").is_file():
            raise SaveError(404, "No such skill.")
        meta = skillstore.read_meta(slug)
        if part == "draft":
            return 200, _save_draft(meta, desc, body)
        return 200, _save_installed(meta, desc, body)
    except SaveError as e:
        return e.status, {"ok": False, "message": e.message}


def _save_draft(meta, desc, body):
    draft = skillstore.skill_dir(meta["slug"]) / "draft"
    if not draft.is_dir() or not meta.get("draft_staged_hash"):
        raise SaveError(409, "There is no suggestion waiting for your OK for this skill.")
    f = draft / "SKILL.md"
    old = f.read_text(encoding="utf-8") if f.is_file() else ""
    new = assemble(meta["name"], desc, body, old)
    if new == old:
        return {"ok": True, "message": "No changes."}
    f.write_text(new, encoding="utf-8")  # not staged again: approve then records "agent + your edits"
    ledger.event("draft-edit", "You edited the draft of %s" % meta["name"], skill=meta["slug"], author="you")
    out = {"ok": True, "message": "Saved. Still waiting for your OK."}
    problem = skillstore.validate_draft(meta, draft)
    if problem:
        out["warning"] = "It can’t be approved yet: %s." % problem
    return out


def _save_installed(meta, desc, body):
    if meta.get("conflict"):
        raise SaveError(409, "Your two copies of this skill differ. Choose which one to keep first.")
    if meta.get("status") != "installed":
        raise SaveError(409, "This skill isn’t active, so there is nothing installed to edit.")
    old = skillstore.current_text(meta)
    new = assemble(meta["name"], desc, body, old)
    if new == old:
        return {"ok": True, "message": "No changes.", "account": skillstore.account_state(meta)}
    try:
        after = skillstore.save_user_edit(meta["slug"], new)  # a version by "you", copied to every local install
    except SystemExit as e:  # skillstore reports refusals this way
        raise SaveError(409, str(e))
    return {"ok": True, "message": "Saved as your version. Your agents will use it in new sessions.",
            "account": skillstore.account_state(after)}


def _installed_meta(slug):
    if not skillstore.SLUG.match(slug) or not (skillstore.skill_dir(slug) / "meta.json").is_file():
        raise SaveError(404, "No such skill.")
    meta = skillstore.read_meta(slug)
    if meta.get("status") != "installed" or not meta.get("version"):
        raise SaveError(409, "This instruction isn’t approved yet, so it can’t go to your Claude account.")
    return meta


def reveal_in_finder(path):
    """Show the file in Finder (macOS) or File Explorer (Windows). The path always comes
    from skillstore.export, never from the request. Returns True if shown."""
    if sys.platform == "darwin":
        try:
            return subprocess.run(["open", "-R", str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    if sys.platform == "win32":
        try:
            subprocess.Popen(["explorer", "/select," + str(os.path.abspath(str(path)))],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            return False
    return False


def reveal(slug, payload):
    try:
        meta = _installed_meta(slug)
        path = skillstore.export(meta)
        if not path:
            raise SaveError(409, "There is nothing to export yet.")
        shown = reveal_in_finder(path)
        return 200, {"ok": True, "path": str(path), "revealed": shown}
    except SaveError as e:
        return e.status, {"ok": False, "message": e.message}


def set_account(slug, payload):
    try:
        if not isinstance(payload, dict) or not isinstance(payload.get("added"), bool):
            raise SaveError(400, "Send {\"added\": true} or {\"added\": false}.")
        _installed_meta(slug)
        try:
            meta = skillstore.mark_added(slug, how="you") if payload["added"] else skillstore.mark_not_added(slug)
        except SystemExit as e:
            raise SaveError(409, str(e))
        return 200, {"ok": True, "state": skillstore.account_state(meta)}
    except SaveError as e:
        return e.status, {"ok": False, "message": e.message}


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "self-improvement"
    sys_version = ""

    def log_message(self, fmt, *args):  # never log the token
        if getattr(self.server, "quiet", False):
            return
        sys.stderr.write("%s %s %s\n" % (self.log_date_time_string(), self.command, urlparse(self.path).path))

    # ---- checks
    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def _token_ok(self, given):
        return bool(given) and secrets.compare_digest(given, self.server.token)

    def _send(self, status, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _deny(self, status=403, message="Forbidden"):
        self._send(status, {"ok": False, "message": message})

    def _touch(self):
        self.server.last_request = time.time()

    # ---- methods
    def do_GET(self):
        self._touch()
        if not self._host_ok():
            return self._deny(403, "Bad host")
        u = urlparse(self.path)
        token = (parse_qs(u.query).get("t") or [""])[0]
        if not self._token_ok(token):
            return self._deny(403, "This page needs the link printed by /show-me-what-you-learned.")
        if u.path == "/health":
            return self._send(200, {"ok": True})
        if u.path == "/setup":
            try:
                html = setup_page_html(self.server.token)
            except Exception as e:
                sys.stderr.write("setup render failed: %r\n" % e)
                return self._send(500, b"Could not build the setup page. See server.log.", "text/plain; charset=utf-8")
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if u.path in ("/", "/index.html"):
            from . import ui
            try:
                html = ui.page_html(server={"token": self.server.token})
            except Exception as e:  # show a plain error, not a stack trace
                sys.stderr.write("render failed: %r\n" % e)
                return self._send(500, b"Could not build the page. See server.log.", "text/plain; charset=utf-8")
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        return self._deny(404, "Not found")

    def do_POST(self):
        self._touch()
        if not self._host_ok():
            return self._deny(403, "Bad host")
        if not self._token_ok(self.headers.get("X-Token", "")):
            return self._deny(403, "Missing or wrong token")
        port = self.server.server_address[1]
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port):
            return self._deny(403, "Bad origin")
        if not (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json":
            return self._deny(415, "Send JSON")
        try:
            length = int(self.headers.get("Content-Length") or "-1")
        except ValueError:
            length = -1
        if length < 0:
            return self._deny(411, "Content-Length required")
        req_path = urlparse(self.path).path
        sm = SETUP_API_PATH.match(req_path)
        max_len = MAX_IMPORT_BODY if (sm and sm.group(1) == "import") else MAX_BODY
        if length > max_len:
            return self._deny(413, "Too large")
        if sm:
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._deny(400, "Invalid JSON")
            with self.server.save_lock:
                status, out = handle_setup_action(sm.group(1), payload)
            return self._send(status, out)
        m = API_PATH.match(req_path)
        if not m:
            return self._deny(404, "Not found")
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._deny(400, "Invalid JSON")
        action = {"save": save_skill, "reveal": reveal, "account": set_account}[m.group(2)]
        with self.server.save_lock:
            try:
                skillstore.sync()  # record any hand edit to a local copy before replacing or removing copies
                status, out = action(m.group(1), payload)
            except SystemExit as e:  # a skillstore refusal we did not anticipate
                status, out = 409, {"ok": False, "message": str(e)}
        self._send(status, out)

    def do_PUT(self):
        self._deny(405, "Method not allowed")

    do_DELETE = do_PATCH = do_PUT


def make_server(port=0, token=None, quiet=False):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.quiet = quiet
    httpd.daemon_threads = True
    httpd.token = token or secrets.token_urlsafe(24)
    httpd.last_request = time.time()
    httpd.save_lock = threading.Lock()
    return httpd


def _write_state(p, port, token):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"port": port, "token": token, "pid": os.getpid()}, f)
    os.chmod(str(tmp), 0o600)
    os.replace(str(tmp), str(p))


def _clear_state(p):
    try:
        if json.loads(p.read_text()).get("pid") == os.getpid():
            p.unlink()
    except (OSError, ValueError):
        pass


def serve(idle=IDLE_SECONDS):
    """Run until idle for `idle` seconds (or the ledger folder disappears)."""
    httpd = make_server()
    port = httpd.server_address[1]
    home = config.home()
    state = state_file()  # resolved once: config.home() would recreate a deleted folder
    _write_state(state, port, httpd.token)

    def watchdog():
        while True:
            time.sleep(min(15, idle))
            if time.time() - httpd.last_request > idle or not home.is_dir():
                httpd.shutdown()
                return

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=httpd.shutdown, daemon=True).start())
    except (ValueError, AttributeError):
        pass
    sys.stderr.write("serving on 127.0.0.1:%d (pid %d)\n" % (port, os.getpid()))
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        httpd.server_close()
        _clear_state(state)


# --------------------------------------------------------------------------
# Start or reuse
# --------------------------------------------------------------------------
def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def _healthy(port, token, timeout=1.5):
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)  # no proxies involved
        c.request("GET", "/health?t=" + token, headers={"Host": "127.0.0.1:%d" % port})
        ok = c.getresponse().status == 200
        c.close()
        return ok
    except (OSError, http.client.HTTPException):
        return False


def running():
    """{port, token, pid} of a live server, or None."""
    try:
        s = json.loads(state_file().read_text())
    except (OSError, ValueError):
        return None
    if _alive(s.get("pid")) and _healthy(s.get("port", 0), s.get("token", "")):
        return s
    return None


def ensure_running(wait=5.0, path="/"):
    """URL of a running page server, starting a detached one if needed. None if it can't start."""
    s = running()
    if s:
        return _url(s["port"], s["token"], path=path)
    (config.home() / "ui").mkdir(parents=True, exist_ok=True)
    log = open(str(config.home() / "ui" / "server.log"), "a")
    si = config.LIB / "si.py"
    kw = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log, "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kw["start_new_session"] = True
    try:
        proc = subprocess.Popen([sys.executable, str(si), "ui-serve"], **kw)
    except OSError:
        return None
    finally:
        log.close()
    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            return None
        s = running()
        if s and s.get("pid") == proc.pid:
            return _url(s["port"], s["token"], path=path)
        time.sleep(0.1)
    try:
        proc.terminate()  # never reported ready; don't leave it behind
    except OSError:
        pass
    return None
