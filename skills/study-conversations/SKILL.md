---
name: study-conversations
description: First full pass over the user's local coding-agent sessions (Claude Code, Codex, Cowork). Uses LangChain's raven-1 to find where the user had to steer the agent, groups that into weaknesses, and drafts skills for the user to approve. Uploads transcripts to OpenRouter and LangChain.
disable-model-invocation: true
---

# Study conversations

Find where the user had to steer their coding agent, name the recurring weaknesses, and draft a skill
for each one. Every weakness also gets a question, so later runs can measure whether the skill worked.

`si` means `python3 <skill-dir>/../_lib/si.py`, where `<skill-dir>` is **the folder containing this
SKILL.md**. Commands run from the user's working directory, so always use the full path. Pass
`--host claude-code` or `--host codex` (whichever agent you are) wherever a command takes `--host`.

## Hard rules

- **Never ask for the OpenRouter key in chat.** The chat is written to the transcripts this tool
  uploads. If `si doctor` says `OPENROUTER_API_KEY` is unset, tell the user to run
  `export OPENROUTER_API_KEY=...` in their own terminal, outside this agent, with a key they can
  revoke, then restart the agent from that terminal.
- **Explain the upload once, then get a yes.** `scan` refuses to upload without `--yes`. Pass `--yes`
  only after the user agreed to that scope.
- **The running session is excluded automatically** when its source is scanned. Do not try to include it.
- **Work from the script output.** Do not read transcripts yourself or paste them back.
- **Nothing is installed without the user's approval.** See the review step.
- **Inside Cowork**, the sandbox usually cannot reach openrouter.ai or the transcript folders. Say so
  and suggest running this from Claude Code or Codex on the same computer instead.

## Steps

1. **Check.** `si doctor --host <you>`. Relay anything it warns about. In particular, Claude Code deletes
   transcripts after 30 days by default (`cleanupPeriodDays`), so the first study only sees that
   window. Mention it once.
2. **Dry run.** `si scan --host <you> --dry-run`. Add `--sources` to narrow it, or `--since 30d`. It
   sends nothing and lists sessions, sizes and requests per source.
3. **Ask once.** Tell the user, in one message: how many sessions and how many MB from which sources;
   that prompts, file contents and tool output go to OpenRouter and LangChain's raven-1 service (US);
   that common secrets are redacted, but that is a safety net, not a guarantee; and the cost (free
   until 2027-01-01, then about $0.00075 per request plus $0.0025 per million input tokens; one
   request per session, plus one per 10 weaknesses). Ask whether to go ahead, and offer a small
   first batch.
4. **Small batch first.** `si scan --host <you> --limit 5 --yes`. Read `si pack`. If the flags look
   like misfires, say so. Then run the full scan with the same scope and `--yes`. Sessions already
   answered are not uploaded again.
5. **Group, question, draft, review.** Follow `<skill-dir>/../_lib/references/loop.md`.
6. **Wrap up.** Give a short summary: sessions studied, weaknesses found, drafts approved or pending,
   and any instructions-file lines you proposed. Name approved skills that are not in the user's Claude
   account yet (`si skills`): Cowork can't use them until the user says "sync my learned skills" in Cowork
   (or, as a fallback, runs `si add-to-claude <slug>` and uploads the file).
   Offer `/show-me-what-you-learned` (`$show-me-what-you-learned` in Codex).
   Mention that `/update-skills` repeats this on new sessions and measures the installed skills.

## Notes

- The ledger lives in `~/.coding-agent-self-improvement/`. It holds quotes from private sessions:
  never copy it into a repository.
- If a request fails, run the same `scan` command again. Only the failures are retried.
