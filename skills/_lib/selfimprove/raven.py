"""Run the vendored agent-trace-analyzer script. It does the uploading, redaction, caching and
evidence resolution; this module only decides which files and questions to give it."""
import json
import os
import subprocess
import sys

from . import config, ledger, sources


def _script():
    return os.environ.get("SELF_IMPROVE_ANALYZER") or str(config.VENDOR_SCRIPT)


def steering_questions():
    """The fixed detection questions: example ids from the vendored analyzer plus our own file."""
    spec = json.loads(config.STEERING_QUESTIONS.read_text(encoding="utf-8"))
    return spec


def steering_arg():
    spec = steering_questions()
    parts = list(spec.get("from_examples", []))
    own = spec.get("questions") or {}
    if own:
        p = config.home() / "tmp" / "steering-own.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(own, indent=2), encoding="utf-8")
        parts.append(str(p))
    return ",".join(parts)


def batch_arg(batch, questions):
    p = config.home() / "tmp" / ("measure-%d.json" % batch)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(questions, indent=2), encoding="utf-8")
    return str(p)


def run(source, questions_arg, out, files=None, exclude=None, dry_run=False, yes=False,
        since=None, limit=None, turns=None, show=0):
    """Returns the script's exit code. Output streams to this process's stdout."""
    cmd = [sys.executable, "-I", _script(), "--source", "codex" if source == "codex" else "claude-code",
           "--questions", questions_arg, "--out", str(out), "--show", str(show)]
    if since:
        cmd += ["--since", since]
    if limit:
        cmd += ["--limit", str(limit)]
    if turns:
        cmd += ["--turns", str(turns)]
    for e in exclude or []:
        cmd += ["--exclude", e]
    if dry_run:
        cmd.append("--dry-run")
    if yes:
        cmd.append("--yes")
    if files is not None:
        cmd += [str(f) for f in files]
    elif source not in ("cowork", "cowork-cloud"):
        r = sources.root(source)
        if r:
            cmd.append(str(r))
    env = dict(os.environ)
    key, where = config.openrouter_key()
    if key and not dry_run:
        bad = config.key_problem(key)
        if bad:
            print("Not sending anything: the OpenRouter key from %s looks wrong: %s." % (where, bad))
            return 2
    if key:
        env["OPENROUTER_API_KEY"] = key
    sys.stdout.flush()
    return subprocess.call(cmd, stdin=subprocess.DEVNULL, env=env)


def detect_out(source):
    return ledger.raven_dir(source) / "detect.jsonl"


def capture_out(source):
    return ledger.raven_dir(source) / "capture.jsonl"


def measure_out(source, batch):
    return ledger.raven_dir(source) / ("measure-%d.jsonl" % batch)
