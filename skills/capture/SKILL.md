---
name: capture
description: Run in the middle of a coding-agent session to turn the places where the user had to steer the agent into a learned skill. LangChain's raven-1 reads this session's full transcript (including parts compacted out of context) and quotes the steering moments; the agent drafts or updates a skill for the user to approve right here. Uploads this session's transcript to OpenRouter and LangChain.
disable-model-invocation: true
---

# Capture

Turn the steering in **this** session into a skill while the user is here to review it.

`si` means `python3 <skill-dir>/../_lib/si.py`, where `<skill-dir>` is **the folder containing this
SKILL.md**. Always use the full path and pass `--host claude-code` or `--host codex` (whichever agent you are).

## Hard rules

- **Never ask for the OpenRouter key in chat.** If it is unset, tell the user to export it in their own
  terminal and restart the agent there.
- **Ask before uploading.** This uploads the current session, including anything pasted into it. If
  the user pasted a secret here, say so and stop.
- **Work from the script output.** Your own memory of the session may be compacted, but the transcript is not.
- **Nothing is installed without the user's approval.**
- **Inside Cowork**, the sandbox usually cannot reach openrouter.ai. Say so, and suggest running
  `/capture` later from Claude Code with `--source cowork --session <id-prefix>`.

## Steps

1. **Dry run.** `si capture --host <you> --dry-run` finds the running session's transcript and shows
   its size and the number of segments (it judges every 3 user turns, so each steering moment is
   found where it happened). If the user named another session, pass `--session <id-prefix>`, plus
   `--source` if it belongs to another agent. If the session it found is not this one, stop and
   ask which one is.
2. **Ask once.** Say what will upload: this session, about N MB, to OpenRouter and LangChain's raven-1
   (US), with common secrets redacted. Ask whether to go ahead. If the user ran `/capture` with a
   note ("capture how I had to fix the migration"), keep that note as the focus.
3. **Run.** `si capture --host <you> --yes`. It prints this session's signals with quotes and line
   numbers, followed by the existing weaknesses.
4. **Group and draft.** Follow `<skill-dir>/../_lib/references/loop.md`, with these differences:
   - Prefer fitting the steering into an existing weakness, and updating that weakness's skill.
   - A new weakness seen only in this session may get a skill now if the user confirms it is a
     recurring problem. Otherwise add it as "observed" and say a later study will check whether it recurs.
   - Standing preferences ("we always…") become proposed `CLAUDE.md`/`AGENTS.md` lines, not skills.
5. **Review inline.** Show the weakness, the quotes, and `si diff <slug>`. The user can approve, tell
   you a change, edit the draft file directly (give its path), or reject it. Run `si approve <slug>`
   only on an explicit yes.
6. **Close.** Name what was installed or staged and where it lives. If it was approved and isn't in the
   user's Claude account, say Cowork can't use it yet: they can say "sync my learned skills" in Cowork
   (or run `si add-to-claude <slug>` as a fallback). Then return to the user's task.

Keep it brief. The user stopped their work to run this.
