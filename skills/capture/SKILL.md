---
name: capture
description: Run in the middle of a session (Claude Code, Codex, or Cowork) to turn the places where the user had to steer the agent into a learned skill. LangChain's raven-1 reads this session's full transcript and quotes the steering moments; the agent drafts or updates a skill for the user to approve right here. Uploads this session's transcript to OpenRouter and LangChain.
disable-model-invocation: true
---

# Capture

Turn the steering in **this** session into a skill while the user is here to review it.

Use the bundled `self-improvement` MCP tools (`si_capture`, `si_open_setup`, `si_weakness`,
`si_draft_skill`, `si_manage_skill`) when available (such as in Cowork). Otherwise, `si` means
`python3 <skill-dir>/../_lib/si.py` with `--host claude-code` or `--host codex`.

## Hard rules

- **Never ask for an API key in chat.** Either an OpenRouter (`sk-or-...`) or LangSmith
  (`lsv2_...`) API key works. If neither valid key is configured, the private local setup page
  opens automatically (or call `si_open_setup` / `si setup`) so the user can paste it safely
  outside chat before continuing.
- **Ask before uploading.** This uploads the current session, including anything pasted into it. If
  the user pasted a secret here, say so and stop.
- **Work from the tool/script output.** Your own memory of the session may be compacted, but the transcript is not.
- **Nothing is installed without the user's approval.**
- **If inside Cowork without the `self-improvement` MCP tools**, say so and suggest enabling the
  bundled `self-improvement` MCP server or running `/capture` from Claude Code with
  `--source cowork --session <id-prefix>`.

## Steps

1. **Dry run.** Call `si_capture(dry_run=True, source="cowork-cloud")` (or `source="cowork"` for a
   local Cowork session; in Claude Code/Codex run `si capture --host <you> --dry-run`). It finds the
   session's transcript and shows its size and the number of segments (it judges every 3 user turns,
   so each steering moment is found where it happened). If the user named another session, pass
   `session` / `--session <id-prefix>`. If the session it found is not this one, stop and ask which one is.
2. **Ask once.** Say what will upload: this session, about N MB, to OpenRouter and LangChain's raven-1
   (US), with common secrets redacted. Ask whether to go ahead. If the user ran `/capture` with a
   note ("capture how I had to fix the migration"), keep that note as the focus.
3. **Run.** Call `si_capture(yes=True, ...)` (or `si capture --host <you> --yes`). It prints this
   session's signals with quotes and line numbers, followed by the existing weaknesses.
4. **Group and draft.** Follow `<skill-dir>/../_lib/references/loop.md`, with these differences:
   - Prefer fitting the steering into an existing weakness, and updating that weakness's skill.
   - A new weakness seen only in this session may get a skill now if the user confirms it is a
     recurring problem. Otherwise add it as "observed" and say a later study will check whether it recurs.
   - Standing preferences ("we always…") become proposed `CLAUDE.md`/`AGENTS.md` lines, not skills.
5. **Review inline.** Show the weakness, the quotes, and the diff (`si_draft_skill(action="diff", ...)`
   / `si diff <slug>`). The user can approve, tell you a change, edit the draft file directly, or
   reject it. Approve (`si_manage_skill(action="approve", ...)` / `si approve <slug>`) only on an explicit yes.
6. **Close.** Name what was installed or staged and where it lives. In Cowork, immediately propose
   the approved skill to the user's Claude account (see `sync-learned-skills`); elsewhere tell the
   user they can say "sync my learned skills" in Cowork (or run `si add-to-claude <slug>`). Then
   return to the user's task.

Keep it brief. The user stopped their work to run this.
