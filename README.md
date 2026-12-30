# Coding agent self-improvement

This plugin finds where you had to steer your coding agent and writes a skill for each recurring weakness. Later runs measure whether the weakness went down. It uses LangChain's [raven-1](https://openrouter.ai/langchain/raven-1) trajectory model (via OpenRouter or the LangSmith LLM Gateway) to read your local Claude Code, Codex, and Cowork sessions.

It's a plugin for Claude Code, Claude Cowork, and Codex: a set of skills plus Python scripts that use only the standard library. Nothing is installed until you approve it, and you can edit every skill it writes by hand.

## How it works

1. **Detect.** raven-1 answers a fixed set of questions about each session: did the user correct the agent? did the agent claim success without testing? did it trial-and-error the build command? Each answer comes with quotes and the transcript line they came from
2. **Group.** Your agent reads only those quotes, never the raw transcripts. It files each moment under an existing weakness or opens a new one, such as "Claims tests pass without running them"
3. **Draft.** For a weakness seen in at least two sessions, the agent drafts a skill and stages it straight through without mid-run prompts, then opens the local review UI automatically. It also writes one raven-1 question that tests for that exact weakness
4. **Approve.** Drafts wait in **Waiting for your OK**. You inspect the diff, edit it inline if you like, and approve or reject it — nothing is installed without your explicit OK
5. **Measure.** Every later run asks each weakness's question about new sessions. It compares how often the weakness shows up before and after the skill was installed, and checks whether the skill loaded at all

raven-1 only answers fixed questions and returns evidence. It writes no text. Grouping and skill writing happen in your own agent (Claude Code, Cowork, or Codex), which is why the plugin runs as skills inside it.

## Commands

| Command | What it does |
|---|---|
| `/study-conversations` | First pass over your history: detect, group into weaknesses, stage skill drafts, and automatically open the local review UI for you to approve or edit them |
| `/update-skills` | The same loop, run periodically. Only uploads sessions that are new or changed, re-measures each installed skill, stages updates, and opens the local review UI |
| `/capture` | Run it right after you correct the agent. Studies the current session turn by turn, finds the moment you steered it, stages a new or updated skill draft, and opens the review UI |
| `/show-me-what-you-learned` | Opens the local review page showing pending skill drafts (**Waiting for your OK**) and **Installed skills**, with inline editing, Claude account sync, and measurement status |
| `review-learned-skills` | Not a command. Say "approve learned-run-tests-first", "reject that draft", "change the skill to also cover lint", or "use it in Cowork" and your agent handles it |
| `sync-learned-skills` | Not a command. In Cowork, say "sync my learned skills" and it saves your approved skills to your Claude account |

In Codex, invoke them as `$study-conversations`, `$capture`, and so on. In Claude Code they may appear namespaced as `/coding-agent-self-improvement:capture`.

Under the hood the skills call one script, `skills/_lib/si.py`. The commands you're most likely to run yourself:

| Script command | What it does |
|---|---|
| `si.py setup` | Opens the private local setup page (`127.0.0.1`) to save an API key, sync cloud Cowork sessions, or import a Claude export ZIP |
| `si.py add-to-claude <slug>` | Writes the upload-ready file for a learned skill and shows it in Finder/Explorer |
| `si.py added <slug>` | Marks a skill as in your Claude account (only needed if the plugin didn't notice the upload) |
| `si.py not-added <slug>` | Undoes that and puts the local Claude Code copy back |
| `si.py skills` | Lists learned skills, their versions, and whether your Claude account has the latest one |

## Prerequisites

- **Python 3.8+** (standard library only — no third-party packages to install).
- **One of the following** for calling LangChain's `raven-1` trajectory model:
  - An **[OpenRouter](https://openrouter.ai/settings/keys) API key** (`sk-or-...`), **or**
  - A **LangSmith organization (org ID) with `raven-1` configured** (enabled by an org admin in **Settings > AI Features**, Plus plan or higher, US LLM Gateway) and a **[LangSmith](https://smith.langchain.com/settings) API key** (`lsv2_pt_...` or `lsv2_sk_...`). If you use a multi-workspace service key with no default workspace, also have your LangSmith Workspace ID (`LANGSMITH_WORKSPACE_ID`) ready.

## Install

### Claude Cowork

1. In Claude Desktop (**Cowork**), go to **Customize > Plugins** and add the marketplace `langchain-samples/coding-agent-self-improvement` (or upload the repo zip).
2. The plugin bundles a local stdlib Python MCP server (`.mcp.json`) so `/study-conversations`, `/update-skills`, `/capture`, and `/show-me-what-you-learned` run directly inside Cowork — including cloud Cowork sessions.
3. Run `/study-conversations`. If you haven't saved a valid OpenRouter or LangSmith API key yet, the private local setup page (`127.0.0.1`) pops open automatically in your browser so you can paste your key safely (never in chat), sync cloud Cowork sessions from your signed-in Claude Desktop account (macOS & Windows), or import a Claude `Export data` ZIP.
4. **Windows note:** `.mcp.json` launches `python3`; ensure `python3` is on your `PATH` (e.g. Python via `winget`, Microsoft Store, or `uv`). Automatic cloud sync reads Claude Desktop's Windows DPAPI + AES-256-GCM cookies (supporting both standard `%APPDATA%\Claude` and MSIX `LocalCache\Roaming\Claude` installs); if a newer Windows Chromium build enables App-Bound Encryption (`v20`), use the setup page's **Import Claude export (.zip / .json)** button instead.

### Claude Code

```
/plugin marketplace add langchain-samples/coding-agent-self-improvement
/plugin install coding-agent-self-improvement@coding-agent-self-improvement
```

### Codex

Run both commands in your terminal, outside the Codex chat:

```bash
codex plugin marketplace add langchain-samples/coding-agent-self-improvement
codex plugin add coding-agent-self-improvement@coding-agent-self-improvement
```

After configuring your OpenRouter or LangSmith API key below, start a new Codex session from that same terminal.

## Set up

Provide your OpenRouter or LangSmith API key (see [Prerequisites](#prerequisites)) in either of two ways:

- **In your browser (automatic on first run):** run `/study-conversations` (or `python3 skills/_lib/si.py setup`). Whenever no valid OpenRouter or LangSmith key is configured yet, the private local setup page (`127.0.0.1`) opens automatically so you can paste your key safely (`0600` permissions under `~/.coding-agent-self-improvement/`).
- **Or in your own terminal, outside the agent:**

```bash
export OPENROUTER_API_KEY=...
# or, using a LangSmith org with raven-1 configured:
export LANGSMITH_API_KEY=...
# optional (only for multi-workspace service keys without a default workspace):
# export LANGSMITH_WORKSPACE_ID=...
```

Never paste an API key into an agent chat. The chat is recorded in the transcripts this plugin uploads.

Then run `/study-conversations`. It scans your sessions, groups recurring steering moments into weaknesses, stages skill drafts, and automatically opens the local review UI in your browser so you can inspect, edit, and approve them (pass `--dry-run` / `dry_run=true` if you want to preview upload sizes first).

## Editing skills by hand

Every skill this plugin writes is a normal `SKILL.md` you can edit.

- **Drafts** are staged in `~/.coding-agent-self-improvement/skills/<slug>/draft/`. Edit them before you approve. The version history records the result as "agent + your edits"
- **Installed skills** are at `~/.claude/skills/learned-<slug>/` and `~/.codex/skills/learned-<slug>/`. Edit either one at any time. On its next run the plugin records your edit as a new version by "you" and copies it to the other agent. It never overwrites a hand edit
- **Conflicts:** if you edit the Claude Code and Codex copies differently, nothing is copied until you pick one (`resolve <slug> --keep claude-code`)
- **Stale drafts:** a draft made before your edit can't be approved. The agent re-drafts from your version instead
- **Lock** a skill to stop the agent from drafting changes to it. **Delete** its folder in both places and the plugin marks it removed
- **Skills in your Claude account** (see Cowork below) have no Claude Code copy. Edit them on the page or in the Codex copy, then sync again ("sync my learned skills" in Cowork)

Every installed skill has a `learned-` prefix, so it's easy to find and remove.

## Where your data lives

Everything the plugin learns lives in `~/.coding-agent-self-improvement/` (override with `SELF_IMPROVE_HOME`): raven-1 answers, weaknesses, drafts, skill versions, the activity log, and the HTML page. These files contain quotes from your sessions. Keep them out of git and don't share them unchecked.

## Privacy

- Each run **uploads transcripts** (prompts, file contents, tool output) to either OpenRouter or LangSmith's US LLM Gateway and to LangChain's raven-1 service (US)
- Pass `--dry-run` (or `dry_run=true`) anytime if you want to preview session counts and upload sizes before sending; nothing is installed as a skill without your approval
- Common API keys, tokens, passwords in URLs, and email addresses are redacted before upload. This is a safety net, not a guarantee: passwords in prose, customer data, and proprietary code aren't caught
- raven-1 is zero data retention per [LangChain's docs](https://docs.langchain.com/langsmith/online-evaluations-trajectory-model). OpenRouter's data policies apply when using an OpenRouter key; LangSmith's LLM Gateway logs metadata-only gateway traces by default when using a LangSmith key
- The UI and the ledger stay on your machine

## Supported sources

| Source | Transcripts | Notes |
|---|---|---|
| Claude Code | `~/.claude/projects` | Kept 30 days by default |
| Codex | `~/.codex/sessions` | Current rollout format only |
| Cowork (local) | Claude app data on the same machine | `local-agent-mode-sessions` |
| Cowork (cloud) | Synced from signed-in Claude Desktop (macOS & Windows) or imported from a Claude `Export data` ZIP | Cached as Claude Code JSONL under `~/.coding-agent-self-improvement/cache/cowork-cloud/` |

Inside Cowork, the bundled local MCP server (`.mcp.json` → `skills/_lib/mcp_server.py`) runs on your computer so `/study-conversations`, `/update-skills`, `/capture`, and `/show-me-what-you-learned` can read local and cloud transcripts and call `raven-1` via OpenRouter or the LangSmith LLM Gateway directly from Cowork.

## Using learned skills in Cowork

Cowork has no local skills folder, so a learned skill reaches Cowork (and claude.ai) through your Claude account. Once it's there, your account also syncs it to Claude Code.

When you approve a skill inside Cowork, Claude immediately proposes or saves it to your account using Cowork's built-in skill tool (`propose_skills`, `save_skill`, or `SendUserFile`). Every approved skill is also mirrored to `~/Documents/Claude learned skills` with a `SYNC.json` for syncing skills approved in Claude Code or Codex:

1. Approve the skill as usual.
2. Install this plugin in Cowork once: **Customize > Plugins**, then upload the repo zip or add the marketplace `langchain-samples/coding-agent-self-improvement`.
3. In Cowork, say **"sync my learned skills"**. With the bundled MCP server it reads the sync bundle directly; otherwise it asks for access to `~/Documents/Claude learned skills`.
4. It proposes/saves each skill that needs syncing verbatim without editing the text.
5. The plugin marks it in your account and removes its own local Claude Code copy so the skill doesn't load twice. Codex keeps a local copy.

After you edit or update a skill, the copy in your account is older. The page says "Updated locally · sync to Claude account", and `si.py skills` says so too. Say "sync my learned skills" again to update it.

To have this happen without asking, ask Cowork to make a daily scheduled task that runs "sync my learned skills".

A few honest caveats:

- `save_skill` is an undocumented Cowork tool. It may ask you to confirm each save, and it could change in a future release
- The sync skill never deletes anything. If you remove a learned skill that's in your account, delete it yourself in **Customize > Skills**
- There's no public API for adding skills to a Claude account. Skills created with Anthropic's Skills API stay in the API and don't reach claude.ai

**Fallback: upload by hand.** Click **Upload manually** on the page, or run `si.py add-to-claude <slug>`. It shows the upload-ready file in Finder/Explorer. In the Claude desktop app, go to **Customize > Skills > Add > Upload skill** and choose that file. This always works, even if `save_skill` changes.

To move the folder, set `"cowork_folder"` in `~/.coding-agent-self-improvement/config.json`. Set it to `""` to turn the folder off.

## Limits

- **History:** Claude Code deletes transcripts after 30 days by default. Raise `cleanupPeriodDays` in `~/.claude/settings.json` if you want the plugin to see more
- **Formats:** Claude Code and Codex transcript formats are internal and can change between versions
- **Measurement is a signal, not an experiment.** Sessions after a skill ships may be different work than the ones before. Every rate shows how many sessions it covers, and a skill isn't called "working" until 10 sessions have run since it was installed
- **Pricing:** raven-1 is in beta and free until 2027-01-01. After that it costs about $0.00075 per request plus $0.0025 per million input tokens, so a few hundred sessions cost cents to a few dollars
- **Sessions per request:** each request is capped at 40 MB and 10 questions. Larger sessions are skipped and reported; scans run sources in parallel (default `--concurrency 8`), combine detect + up to 4 active weaknesses into 1 pass for brand-new sessions, process regular sessions first, and automatically chunk oversized sessions (`> 5 MB`) into 10-turn segments (`--large-mb`, `--large-turns`, `--no-thinking`). In Cowork, long `si_scan` runs continue in the background without a 10-minute timeout and can be polled with `si_scan_status`

## How this differs from built-in features

- **Claude Code `/insights`:** writes a report on your recent sessions, including friction points. It doesn't write skills
- **Auto memory (Claude Code) and Codex Memories:** save corrections and preferences as notes
- **This plugin:** turns recurring corrections into skills, keeps a record of each weakness over time, and measures with the same question whether the skill reduced it

These work together. Use memory for facts and preferences, and this plugin for procedures your agent keeps getting wrong.

## Credits

The upload, redaction, caching, and evidence resolution come from Harrison Chase's [agent-trace-analyzer](https://github.com/hwchase17/agent-trace-analyzer). It's vendored at `skills/_lib/vendor/agent-trace-analyzer/` (MIT, extended with LangSmith LLM Gateway support), with the source commit in `VENDORED.md`. If you only want to ask raven-1 your own questions about your sessions, use that skill directly.

## Repo layout

```
coding-agent-self-improvement/
├── .claude-plugin/              # Claude Code & Cowork plugin + marketplace manifests
├── .codex-plugin/               # Codex plugin manifest
├── .mcp.json                    # Bundled local stdio MCP server for Cowork
├── skills/
│   ├── study-conversations/     # detect, group, draft, approve
│   ├── update-skills/           # the same loop, incremental, plus measurement
│   ├── capture/                 # the current session, turn by turn
│   ├── show-me-what-you-learned/
│   ├── review-learned-skills/   # approve, reject, edit, lock in chat
│   ├── sync-learned-skills/     # in Cowork: save approved skills to your Claude account
│   └── _lib/                    # shared code (not a skill)
│       ├── si.py                # CLI the skills call
│       ├── mcp_server.py        # local stdio MCP server (zero dependencies)
│       ├── selfimprove/         # sources, cloud Cowork sync, ledger, skill store, UI
│       ├── questions/           # the fixed detection questions
│       ├── references/          # how to write skills and questions
│       ├── ui/                  # HTML templates (learned skills + local setup)
│       └── vendor/agent-trace-analyzer/
└── tests/
```

## Development

```bash
python3 -m unittest discover tests
```

Tests use a fake analyzer and temporary folders. They don't call raven-1 or touch your real sessions.

## License

MIT. See [LICENSE](LICENSE).
