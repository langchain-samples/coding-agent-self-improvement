"""Run the vendored agent-trace-analyzer script. It does the uploading, redaction, caching and
evidence resolution; this module plans files, size tiers, combined passes, and concurrency."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import config, ledger, sources

MAX_QUESTIONS = 10  # raven-1 accepts at most 10 questions per request


def _script():
    return os.environ.get("SELF_IMPROVE_ANALYZER") or str(config.VENDOR_SCRIPT)


def steering_questions():
    """The fixed detection questions: example ids from the vendored analyzer plus our own file."""
    return json.loads(config.STEERING_QUESTIONS.read_text(encoding="utf-8"))


def steering_question_ids():
    spec = steering_questions()
    return list(spec.get("from_examples", [])) + list((spec.get("questions") or {}).keys())


def _question_hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def steering_question_hashes():
    spec = steering_questions()
    out = {qid: "example:" + qid for qid in spec.get("from_examples", [])}
    for qid, q in (spec.get("questions") or {}).items():
        out[qid] = _question_hash(q)
    return out


def batch_question_hashes(questions):
    return {qid: _question_hash(q) for qid, q in (questions or {}).items()}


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


def combined_arg(batch, questions):
    return steering_arg() + "," + batch_arg(batch, questions)


def parse_since(s):
    m = re.fullmatch(r"(\d+)([hdw])", s or "")
    return int(m.group(1)) * {"h": 3600, "d": 86400, "w": 604800}[m.group(2)] if m else None


def select_files(source, exclude=None, since=None, limit=None):
    """Newest-first transcript files for `source`, filtered by exclude/since/limit."""
    files = sources.list_files(source)
    excl = list(exclude or [])
    if excl:
        files = [f for f in files if not any(e in f.stem for e in excl)]
    secs = parse_since(since)
    if secs is not None:
        cutoff = time.time() - secs
        files = [f for f in files if f.stat().st_mtime >= cutoff]
    if limit is not None and limit > 0:
        files = files[:limit]
    return files


def detect_out(source):
    return ledger.raven_dir(source) / "detect.jsonl"


def capture_out(source):
    return ledger.raven_dir(source) / "capture.jsonl"


def measure_out(source, batch):
    return ledger.raven_dir(source) / ("measure-%d.jsonl" % batch)


def combined_out(source, batch):
    return ledger.raven_dir(source) / ("combined-%d.jsonl" % batch)


def _scan_cache_path(source):
    return ledger.raven_dir(source) / "scan-cache.json"


def load_scan_cache(source):
    p = _scan_cache_path(source)
    if not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_scan_cache(source, data):
    p = _scan_cache_path(source)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(p))


def _file_sig(path):
    st = path.stat()
    return st.st_size, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))


def _answered_stems(out_path):
    stems = set()
    for r in ledger.read_jsonl(out_path):
        if "answers" in r and r.get("session"):
            stems.add(r["session"])
    return stems


def _cache_covers(cache_entry, file_path, required_qhashes):
    if not isinstance(cache_entry, dict):
        return False
    try:
        size, mtime_ns = _file_sig(file_path)
    except OSError:
        return False
    if cache_entry.get("size") != size or cache_entry.get("mtime_ns") != mtime_ns:
        return False
    have = cache_entry.get("qhashes")
    if not isinstance(have, dict):
        return False
    return all(have.get(qid) == qh for qid, qh in required_qhashes.items())


def record_combined_cache(source, files, out_path, qhashes):
    """Record files successfully answered in `combined-*.jsonl` so later passes don't re-upload them."""
    done = _answered_stems(out_path)
    if not done:
        return
    cache = load_scan_cache(source)
    changed = False
    for f in files:
        if f.stem not in done:
            continue
        try:
            size, mtime_ns = _file_sig(f)
        except OSError:
            continue
        prev = cache.get(f.stem)
        merged_q = dict(prev.get("qhashes") or {}) if (
            isinstance(prev, dict) and prev.get("size") == size and prev.get("mtime_ns") == mtime_ns
        ) else {}
        merged_q.update(qhashes)
        cache[f.stem] = {"size": size, "mtime_ns": mtime_ns, "qhashes": merged_q}
        changed = True
    if changed:
        save_scan_cache(source, cache)


def plan_source_jobs(source, files, batches, detect_only=False, measure_only=False):
    """Build independent scan jobs for one source, each writing to a distinct `--out` file.

    When `detect` + batch 0 fit within raven-1's 10-question limit, brand-new sessions (not yet
    in `detect.jsonl` or `measure-0.jsonl`) are sent in ONE combined request instead of two.
    """
    if not files:
        return []
    st_hashes = steering_question_hashes()
    scan_cache = load_scan_cache(source)
    detect_stems = _answered_stems(detect_out(source))
    batch0 = batches.get(0) if batches else None
    batch0_hashes = batch_question_hashes(batch0) if batch0 else {}
    can_combine = (
        (not detect_only)
        and (not measure_only)
        and bool(batch0)
        and (len(st_hashes) + len(batch0) <= MAX_QUESTIONS)
    )
    measure0_stems = _answered_stems(measure_out(source, 0)) if can_combine else set()

    combined_files = []
    detect_files = []
    measure_files = {b: [] for b in batches}

    for f in files:
        entry = scan_cache.get(f.stem)
        has_combined_detect = _cache_covers(entry, f, st_hashes)
        if can_combine:
            has_combined_b0 = _cache_covers(entry, f, batch0_hashes)
            brand_new = (f.stem not in detect_stems) and (f.stem not in measure0_stems) and (not has_combined_detect)
            if brand_new:
                combined_files.append(f)
            else:
                if not has_combined_detect:
                    detect_files.append(f)
                if not has_combined_b0:
                    measure_files[0].append(f)
        else:
            if not measure_only and not has_combined_detect:
                detect_files.append(f)
            if not detect_only and 0 in batches and not _cache_covers(entry, f, batch0_hashes):
                measure_files[0].append(f)

        if not detect_only:
            for b in batches:
                if b != 0:
                    measure_files[b].append(f)

    jobs = []
    if combined_files:
        qhashes = dict(st_hashes)
        qhashes.update(batch0_hashes)
        jobs.append({
            "kind": "combined",
            "source": source,
            "label": "detecting steering + measuring %d weakness%s (%s) in 1 pass" % (
                len(batch0), "es" if len(batch0) > 1 else "", ", ".join(batch0)
            ),
            "questions_arg": combined_arg(0, batch0),
            "out": combined_out(source, 0),
            "files": combined_files,
            "qhashes": qhashes,
        })
    if detect_files:
        jobs.append({
            "kind": "detect",
            "source": source,
            "label": "detecting where you steered the agent",
            "questions_arg": steering_arg(),
            "out": detect_out(source),
            "files": detect_files,
        })
    if not detect_only:
        for b, qs in sorted(batches.items()):
            mfiles = measure_files.get(b) or []
            if mfiles:
                jobs.append({
                    "kind": "measure",
                    "source": source,
                    "batch": b,
                    "label": "measuring %d weakness%s (%s)" % (len(qs), "es" if len(qs) > 1 else "", ", ".join(qs)),
                    "questions_arg": batch_arg(b, qs),
                    "out": measure_out(source, b),
                    "files": mfiles,
                })
    return jobs


def partition_by_size(files, large_mb):
    """Split files into (regular, large) tiers, each sorted smallest-first."""
    if not large_mb or large_mb <= 0:
        return list(files), []
    limit_bytes = int(large_mb * 1024 * 1024)
    regular, large = [], []
    for f in files:
        try:
            sz = f.stat().st_size
        except OSError:
            sz = 0
        (large if sz > limit_bytes else regular).append((sz, f))
    regular.sort(key=lambda pair: pair[0])
    large.sort(key=lambda pair: pair[0])
    return [f for _, f in regular], [f for _, f in large]


def run(source, questions_arg, out, files=None, exclude=None, dry_run=False, yes=False,
        since=None, limit=None, turns=None, show=0, concurrency=None, no_thinking=False,
        capture_output=False):
    """Run the vendored analyzer. Returns exit code (or `(rc, output)` when `capture_output=True`)."""
    cfg = config.load()
    conc = int(concurrency if concurrency is not None else cfg.get("scan_concurrency", 8))
    cmd = [sys.executable, "-I", _script(), "--source", "codex" if source == "codex" else "claude-code",
           "--questions", questions_arg, "--out", str(out), "--show", str(show), "--concurrency", str(max(1, conc))]
    if no_thinking or cfg.get("no_thinking"):
        cmd.append("--no-thinking")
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
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    key, where = config.openrouter_key()
    if key and not dry_run:
        bad = config.key_problem(key)
        if bad:
            msg = "Not sending anything: the OpenRouter key from %s looks wrong: %s.\n" % (where, bad)
            if capture_output:
                return 2, msg
            sys.stdout.write(msg)
            return 2
    if key:
        env["OPENROUTER_API_KEY"] = key
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if capture_output:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            **kw,
        )
        return proc.returncode, proc.stdout or ""
    sys.stdout.flush()
    return subprocess.call(cmd, stdin=subprocess.DEVNULL, env=env, **kw)


def run_job(job, dry_run=False, yes=False, concurrency=None, no_thinking=False,
            large_mb=None, large_turns=None, capture_output=False):
    """Run one planned job, executing regular sessions first and auto-chunking oversized ones."""
    cfg = config.load()
    l_mb = cfg.get("large_session_mb", 5.0) if large_mb is None else large_mb
    l_turns = int(cfg.get("large_session_turns", 10) if large_turns is None else large_turns)
    regular, large = partition_by_size(job["files"], l_mb)
    chunks = []
    if capture_output:
        chunks.append("\n== %s: %s ==\n" % (job["source"], job["label"]))
    else:
        print("\n== %s: %s ==" % (job["source"], job["label"]))

    failures = 0
    if regular:
        res = run(
            job["source"], job["questions_arg"], job["out"],
            files=regular, dry_run=dry_run, yes=yes,
            concurrency=concurrency, no_thinking=no_thinking,
            capture_output=capture_output,
        )
        if capture_output:
            rc, txt = res
            chunks.append(txt)
        else:
            rc = res
        failures += rc != 0

    if large:
        note = "(auto-chunking %d oversized session(s) > %.1f MB into %d-turn segments)\n" % (
            len(large), l_mb, l_turns
        )
        if capture_output:
            chunks.append(note)
        else:
            sys.stdout.write(note)
        res = run(
            job["source"], job["questions_arg"], job["out"],
            files=large, dry_run=dry_run, yes=yes,
            turns=max(1, l_turns), concurrency=concurrency, no_thinking=no_thinking,
            capture_output=capture_output,
        )
        if capture_output:
            rc, txt = res
            chunks.append(txt)
        else:
            rc = res
        failures += rc != 0

    if not dry_run and job["kind"] == "combined":
        record_combined_cache(job["source"], job["files"], job["out"], job["qhashes"])

    if capture_output:
        return failures, "".join(chunks)
    return failures
