---
name: inbox-ota-ai
description: Run Inbox OTA AI ("The Matcher"), which matches Booking.com and Expedia notification emails to PMS reservations. Use when the user asks to run the agent, check OTA notices against the PMS, see what mismatches are waiting, mark a finding as dealt with, or asks how the agent is doing. Trigger phrases: "run the matcher", "/inbox-ota-ai", "check the OTA emails", "any mismatches", "what is waiting for me", "cancellation still live".
---

# inbox-ota-ai

Runs Inbox OTA AI and works its review queue. Everything happens from the repo root; every
command below exists and works. The agent only reads: it never writes to a guest, an OTA or
the PMS (an optional, approved PMS note aside).

## Before anything else

Read `README.md` if you have not this session, and `workflows/10-match.md` for the loop. If
the user has never run this agent, start at `workflows/00-setup.md` instead.

## The loop

**1. Check the agent is healthy.**

```bash
make doctor
```

Any `FAIL` line has a fix hint. Fix it before going further. A `PMS export` warning means the CSV is
old: ask the user to refresh `data/imports/reservations.csv`, or every check will wait.

**2. Run one pass, and the recheck.**

```bash
make run                         # new OTA notices
make run ARGS="--job recheck"    # notices that were waiting for the PMS
make run ARGS="--dry-run"        # compute and print, write nothing
```

If `llm.provider` is `interactive`, a run may stop with exit code 3 and park a question in
`data/pending/`. That is expected: read each `*.prompt.md`, write your answer as JSON to the matching
`*.answer.json` following the schema exactly, then run the same command again.

**3. Show what is waiting.**

```bash
make review
python3 tools/review.py show <id>
```

Summarize each finding in plain words: which OTA, which booking number, what the PMS says, what differs,
and what a person would do (fix the PMS, or answer in the extranet). Do not paste raw JSON.

**4. Record the person's decision.**

```bash
python3 tools/review.py approve <id> --note "fixed in the PMS"
python3 tools/review.py reject <id> --reason "false alarm"
```

`approve` means they dealt with it. There is nothing to edit or send: this agent drafts no message.
Never approve for them.

**5. Report.**

```bash
make report
```

## Rules

- **Shadow means nothing is written.** Never work around a blocked write; the message says what to do.
- **Going live is the hotel's decision.** Only raise it after `workflows/90-go-live.md` is worked through.
- **Never change `autonomy`** from `draft`, and never send anything through this agent.
- **A missing or old PMS export is a stop sign**, not something to bypass with the mock PMS on a real hotel.
- **Never print or paste a credential.**
- If a run fails, read the whole error, fix the cause, re-run, and note what you learned in
  `workflows/99-troubleshooting.md`.
