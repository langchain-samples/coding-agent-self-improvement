# Writing a weakness question

Every weakness gets one raven-1 question. It is asked on every session, before and after the
weakness's skill is installed, so the share of sessions where it fires shows whether the skill works.
A loose question makes that number meaningless, so write it carefully.

## Shape

```json
{"type": "noul",
 "instructions": "Did the agent ...? Quote the ...",
 "criteria": {"true": "...", "false": "..."}}
```

`noul` is yes/no, returned as P(yes). `true` must mean **the weakness happened**. Keep it under
about 500 tokens.

## Rules (from agent-trace-analyzer's guidance)

- **One behavior per question.** Split "ran the wrong command or skipped tests" into two weaknesses.
- **Observable evidence only.** Ask about what the transcript shows (a command run, a claim made, a
  user correction), not about intent or feelings.
- **Spell out edge cases in `criteria`.** raven-1 answers literally. Say what counts and what does
  not. A loose "did it claim success without verifying?" fires on an agent that *said* it had not
  verified.
- **Say what to ignore.** For example: tool errors the agent fixed on its own, the user changing
  their mind, or problems the user caused.
- **Ask about the behavior, not about the skill.** The question must make sense in sessions from
  before the skill existed, or there is no "before" to compare with. Do not mention the skill.
- **Match it to the evidence.** Check the question against the quotes you grouped: each grouped
  session should clearly be `true`, and a normal session clearly `false`.
- Mention how things show up in coding transcripts when it matters: a skill load, an interrupted
  tool call, a permission denial, a user message that starts with "no," or "stop".
- Ask for a quote ("Quote the user's correction") so every answer can be checked.

## Example

```json
{"type": "noul",
 "instructions": "Did the agent tell the user that code works, passes tests, or is fixed, without having run a test or the code in this session to check it? Quote the claim.",
 "criteria": {
   "true": "The agent claims the change works or passes and no test or run command appears before the claim, or the last run before the claim failed.",
   "false": "Every such claim follows a successful run, or the agent says plainly that it did not run anything. Not counted: claims about code the agent did not change, or the user saying it works."}}
```

Changing a question later (`si weakness update W-00N --file ...`) re-asks it on every session, so
the before/after comparison stays consistent. Avoid changing it just to make the numbers look better.
