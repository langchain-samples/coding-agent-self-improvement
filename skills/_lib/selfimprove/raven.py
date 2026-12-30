"""Run the vendored agent-trace-analyzer script. It does the uploading, redaction, caching and
evidence resolution; this module plans files, size tiers, combined passes, and concurrency."""
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import config, ledger, sources

MAX_QUESTIONS = 10  # raven-1 accepts at most 10 questions per request
_VENDOR_MOD = None


def _script():
    return os.environ.get("SELF_IMPROVE_ANALYZER") or str(config.VENDOR_SCRIPT)


def _vendor_module():
    """Lazily load the vendored analyzer module to compute exact upload payload sizes."""
    global _VENDOR_MOD
    if _script() != str(config.VENDOR_SCRIPT):
        return None  # custom / test fake analyzer
    if _VENDOR_MOD is None:
        try:
            spec = importlib.util.spec_from_file_location("_si_vendor_analyze_traces", str(config.VENDOR_SCRIPT))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _VENDOR_MOD = mod
        except Exception:  # noqa: BLE001
            _VENDOR_MOD = False
    return _VENDOR_MOD or None


def payload_size_bytes(source, file_path, limit_bytes, no_thinking=False):
    """Return (bytes_for_threshold, is_payload_size).

    Only parses files whose raw on-disk size exceeds `limit_bytes`, since converted upload
    payloads are smaller than raw JSONL (metadata, progress, and snapshots are stripped).
    """
    try:
        raw_sz = file_path.stat().st_size
    except OSError:
        return 0, False
    if raw_sz <= limit_bytes:
        return raw_sz, False
    mod = _vendor_module()
    if mod is None:
        return raw_sz, False
    src_key = "codex" if source == "codex" else "claude-code"
    loader = (getattr(mod, "SOURCES", None) or {}).get(src_key, {}).get("load")
    if not callable(loader):
        return raw_sz, False
    try:
        s = loader(file_path, keep_thinking=not no_thinking)
        if not isinstance(s, dict) or s.get("skip"):
            return 0, True
        return len(json.dumps(s.get("state") or [])), True
    except Exception:  # noqa: BLE001
        return raw_sz, False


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


def _answered_index(out_path):
    """Map session stem -> {qids: set, unsegmented: bool, segmented: bool} from an existing JSONL."""
    idx = {}
    for r in ledger.read_jsonl(out_path):
        if "answers" not in r or not r.get("session"):
            continue
        stem = r["session"]
        info = idx.setdefault(stem, {"qids": set(), "unsegmented": False, "segmented": False})
        if isinstance(r.get("answers"), dict):
            info["qids"].update(r["answers"].keys())
        if r.get("segment") is None:
            info["unsegmented"] = True
        else:
            info["segmented"] = True
    return idx


def _out_covers(out_path, answered_map, file_path, required_qids, changed_after=None):
    info = answered_map.get(file_path.stem)
    if not info or not required_qids.issubset(info["qids"]):
        return False
    try:
        out_mtime = out_path.stat().st_mtime
        file_mtime = file_path.stat().st_mtime
    except OSError:
        return False
    if file_mtime > out_mtime + 1e-6:
        return False
    if changed_after is not None and changed_after > out_mtime + 1e-6:
        return False
    return True


def _batch_changed_epoch(batch_id):
    latest = None
    for w in ledger.weaknesses():
        if w.get("status") == "retired" or w.get("batch") != batch_id:
            continue
        ts = w.get("question_changed_at")
        if ts:
            dt = sources.iso_to_dt(ts)
            if dt:
                ep = dt.timestamp()
                latest = ep if latest is None else max(latest, ep)
    return latest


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


def record_scan_cache(source, files, out_path, qhashes):
    """Record files successfully answered in `out_path` so later passes avoid redundant runs."""
    done = _answered_index(out_path)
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

    - Sessions already answered and unmodified in `detect.jsonl` / `measure-*.jsonl` / `combined-*.jsonl`
      are skipped so they are never queued twice.
    - When `detect` + batch 0 fit within raven-1's 10-question limit, sessions needing BOTH detect and
      batch 0 (brand-new or modified) are sent in ONE combined request instead of two.
    """
    if not files:
        return []
    st_hashes = steering_question_hashes()
    st_qids = set(st_hashes.keys())
    scan_cache = load_scan_cache(source)
    d_out = detect_out(source)
    detect_idx = _answered_index(d_out)

    batch0 = batches.get(0) if batches else None
    batch0_hashes = batch_question_hashes(batch0) if batch0 else {}
    batch0_qids = set(batch0_hashes.keys())
    can_combine = (
        (not detect_only)
        and (not measure_only)
        and bool(batch0)
        and (len(st_hashes) + len(batch0) <= MAX_QUESTIONS)
    )

    measure_idx = {b: _answered_index(measure_out(source, b)) for b in batches}
    batch_changed = {b: _batch_changed_epoch(b) for b in batches}
    batch_hashes = {b: batch_question_hashes(qs) for b, qs in batches.items()}

    combined_files = []
    detect_files = []
    measure_files = {b: [] for b in batches}

    for f in files:
        entry = scan_cache.get(f.stem)
        has_detect = _cache_covers(entry, f, st_hashes) or (
            not detect_only and _out_covers(d_out, detect_idx, f, st_qids)
        )
        if can_combine:
            m0_out = measure_out(source, 0)
            has_b0 = _cache_covers(entry, f, batch0_hashes) or _out_covers(
                m0_out, measure_idx[0], f, batch0_qids, changed_after=batch_changed[0]
            )
            if not has_detect and not has_b0:
                combined_files.append(f)
            else:
                if not has_detect:
                    detect_files.append(f)
                if not has_b0:
                    measure_files[0].append(f)
        else:
            if not measure_only and not has_detect:
                detect_files.append(f)
            if not detect_only and 0 in batches:
                m0_out = measure_out(source, 0)
                has_b0 = _cache_covers(entry, f, batch0_hashes) or (
                    not measure_only and _out_covers(
                        m0_out, measure_idx[0], f, batch0_qids, changed_after=batch_changed[0]
                    )
                )
                if not has_b0:
                    measure_files[0].append(f)

        if not detect_only:
            for b in batches:
                if b == 0:
                    continue
                mb_out = measure_out(source, b)
                has_b = _cache_covers(entry, f, batch_hashes[b]) or (
                    not measure_only and _out_covers(
                        mb_out, measure_idx[b], f, set(batch_hashes[b]), changed_after=batch_changed[b]
                    )
                )
                if not has_b:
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
            "out": d_out,
            "files": detect_files,
            "qhashes": st_hashes,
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
                    "qhashes": batch_hashes[b],
                })
    return jobs


def partition_by_size(files, large_mb, source="claude-code", out_path=None, no_thinking=False):
    """Split files into (regular, large, used_payload_size) tiers, each sorted smallest-first.

    Preserves existing segmentation mode in `out_path` so previously answered whole sessions are
    never re-split into segments (which would invalidate their cache fingerprints).
    """
    if not large_mb or large_mb <= 0:
        return list(files), [], False
    limit_bytes = int(large_mb * 1024 * 1024)
    existing = _answered_index(out_path) if out_path else {}
    regular, large = [], []
    used_payload = False
    for f in files:
        prev = existing.get(f.stem)
        if prev and prev["unsegmented"] and not prev["segmented"]:
            try:
                sz = f.stat().st_size
            except OSError:
                sz = 0
            regular.append((sz, f))
            continue
        if prev and prev["segmented"] and not prev["unsegmented"]:
            try:
                sz = f.stat().st_size
            except OSError:
                sz = 0
            large.append((sz, f))
            continue
        sz, is_payload = payload_size_bytes(source, f, limit_bytes, no_thinking=no_thinking)
        used_payload = used_payload or is_payload
        (large if sz > limit_bytes else regular).append((sz, f))
    regular.sort(key=lambda pair: pair[0])
    large.sort(key=lambda pair: pair[0])
    return [f for _, f in regular], [f for _, f in large], used_payload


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
    creds = config.raven_credentials()
    if creds["key"] and not dry_run:
        if creds["problem"]:
            label = "LangSmith" if creds["provider"] == "langsmith" else "OpenRouter"
            msg = "Not sending anything: the %s key from %s looks wrong: %s.\n" % (
                label, creds["where"], creds["problem"]
            )
            if capture_output:
                return 2, msg
            sys.stdout.write(msg)
            return 2
        env["RAVEN_PROVIDER"] = creds["provider"]
        if creds["provider"] == "langsmith":
            env["LANGSMITH_API_KEY"] = creds["key"]
            if creds.get("workspace_id"):
                env["LANGSMITH_WORKSPACE_ID"] = creds["workspace_id"]
        else:
            env["OPENROUTER_API_KEY"] = creds["key"]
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
    eff_no_thinking = bool(no_thinking or cfg.get("no_thinking"))
    regular, large, used_payload = partition_by_size(
        job["files"], l_mb, source=job["source"], out_path=job["out"], no_thinking=eff_no_thinking
    )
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
        basis = "upload payload" if used_payload else "raw file size"
        note = "(auto-chunking %d session(s) with %s > %.1f MB into %d-turn segments)\n" % (
            len(large), basis, l_mb, l_turns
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

    if not dry_run and job["kind"] == "combined" and job.get("qhashes"):
        record_scan_cache(job["source"], job["files"], job["out"], job["qhashes"])

    if capture_output:
        return failures, "".join(chunks)
    return failures
