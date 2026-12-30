---
name: study-conversations
description: First full pass over the user's coding-agent sessions (Claude Code, Codex, local and cloud Cowork). Uses LangChain's raven-1 to find where the user had to steer the agent, groups that into weaknesses, and drafts skills for the user to approve. Uploads transcripts to OpenRouter and LangChain.
disable-model-invocation: true
---

# Study conversations

Find where the user had to steer their agent across Claude Code, Codex, and Cowork (local and cloud),
name the recurring weaknesses, and draft a skill for each one. Every weakness also gets a question,
so later runs can measure whether the skill worked.

How to run commands:
- **In Claude Cowork (or whenever the bundled `self-improvement` MCP tools are available):** use the
  MCP tools (`si_doctor`, `si_open_setup`, `si_sync_cloud_cowork`, `si_scan`, `si_pack`, `si_status`,
  `si_weakness`, `si_draft_skill`, `si_manage_skill`, `si_open_ui`). They run locally on the user's
  computer, so they can read local and cloud Cowork transcripts and reach `openrouter.ai`.
- **In Claude Code or Codex terminal (without MCP):** `si` means `python3 <skill-dir>/../_lib/si.py`,
  where `<skill-dir>` is **the folder containing this SKILL.md**. Pass `--host claude-code` or
  `--host codex`.

## Hard rules

- **Never ask for an API key in chat.** The chat is written to transcripts this tool uploads.
  Either an **OpenRouter** key (`sk-or-...`) or a **LangSmith** API key (`lsv2_...`, from a
  LangSmith org with `raven-1` turned on in **Settings > AI Features**) works.
  If `si_doctor` / `si doctor` says no valid key is configured:
  - The private `127.0.0.1` setup page pops open automatically (or call `si_open_setup` / `si setup`
    if needed) so the user can paste an OpenRouter or LangSmith key into a password box (saved with
    `0600` permissions under `~/.coding-agent-self-improvement/`). Wait for them to save a key and
    reply before scanning.
  - Or they can set `export OPENROUTER_API_KEY=...` or `export LANGSMITH_API_KEY=...` in their own
    terminal outside the agent.
- **Explain the upload once, then get a yes.** `scan` refuses to upload without `yes=true` / `--yes`.
  Pass `yes=true` / `--yes` only after the user agreed to that scope.
- **The running session is excluded automatically** when its source is scanned. Do not try to include it.
- **Work from the tool/script output.** Do not read transcripts yourself or paste them back.
- **Nothing is installed without the user's approval.** See the review step.
- **If running inside Cowork without the `self-improvement` MCP tools:** the sandbox cannot reach
  `openrouter.ai` or host transcripts. Ask the user to enable the plugin's `self-improvement` local
  MCP server in Claude Desktop, or run `/study-conversations` from Claude Code / Codex on the same Mac.

## Steps

1. **Check.** Call `si_doctor` (or `si doctor --host <you>`). Relay anything it warns about. If no
   valid OpenRouter or LangSmith API key is configured, the private local setup page opens
   automatically (or call `si_open_setup` / `si setup`) so the user can paste their key in the
   browser and come back. Wait for them to confirm it is saved before scanning. Mention once if
   Claude Code's `cleanupPeriodDays` is 30.
2. **Dry run (including cloud Cowork).** Call `si_scan(dry_run=True)` (or `si scan --host <you> --dry-run`).
   On macOS and Windows with Claude Desktop signed in, this automatically syncs cloud Cowork sessions
   (`cowork-cloud`) alongside local `cowork`, `claude-code`, and `codex` transcripts. Add `sources`
   or `since="30d"` to narrow it. It uploads nothing and lists sessions, sizes, and requests per source.
   If no cloud Cowork sessions were found (for example on Linux or if Windows App-Bound Encryption is enabled),
   mention they can import a Claude `Export data` ZIP on the setup page (`si_open_setup`).
3. **Ask once.** Tell the user, in one message: how many sessions and how many MB from which sources;
   that prompts, file contents and tool output go to OpenRouter and LangChain's raven-1 service (US);
   that common secrets are redacted, but that is a safety net, not a guarantee; and the cost (free
   until 2027-01-01, then about $0.00075 per request plus $0.0025 per million input tokens; one
   request per session, plus one per 10 weaknesses). Ask whether to go ahead, and offer a small
   first batch.
4. **Small batch first.** Call `si_scan(yes=True, limit=5)` (or `si scan --host <you> --limit 5 --yes`).
   Read `si_pack` (`si pack`). If the flags look like misfires, say so. Then run the full scan with
   the same scope and `yes=true` / `--yes`. Sessions already answered are not uploaded again.
   If `si_scan` returns a running `job_id`, poll `si_scan_status(job_id=..., wait_seconds=30)` until
   completed (scans run sources in parallel and auto-chunk oversized sessions > 5 MB, with no 10-minute
   kill switch).
5. **Group, question, draft, review.** Follow `<skill-dir>/../_lib/references/loop.md`.
6. **Wrap up.** Give a short summary: sessions studied, weaknesses found, drafts approved or pending,
   and any instructions-file lines you proposed. If running in Cowork, propose any newly approved skills
   directly to the user's Claude account (see `sync-learned-skills`); otherwise name approved skills
   not yet in their Claude account (`si_status(view="skills")` / `si skills`) and mention saying
   "sync my learned skills" in Cowork.
   Offer `/show-me-what-you-learned` (`$show-me-what-you-learned` in Codex).
   Mention that `/update-skills` repeats this on new sessions and measures the installed skills.

## Notes

- The ledger lives in `~/.coding-agent-self-improvement/`. It holds quotes from private sessions:
  never copy it into a repository.
- If a request fails, run the same `scan` command again. Only the failures are retried.
