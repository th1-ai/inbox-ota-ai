# 20 - Re-check notices that are waiting

**Objective.** A new or changed OTA booking may reach the PMS a few minutes after the
notice reaches the mailbox, because the channel manager lags. This job looks again at
every notice marked `waiting` and settles it.

**Command.** `make run ARGS="--job recheck"`. The schedule runs it every 30 minutes
(`schedule.recheck` in `config/agent.yaml`).

## Steps

1. Run the job. It reads every `ota_matches` row with result `waiting`.
2. For each, it compares again against the current PMS data, with the clock on the
   run. Outcomes:
   - The booking is now in the PMS and agrees: `ok`, item `skipped`, nobody is told.
   - Still not there after `ota.grace_minutes`: `mismatch: not in PMS`, item `needs_human`.
   - Still inside the window, or the export is still stale: stays `waiting`; the
     `recheck_count` on the match goes up.
3. When a `waiting` notice settles, the handoff done file (if the notice came by the
   router) is rewritten with the final outcome, so the done file is always the truth.

## Check

```bash
make run ARGS="--job recheck --dry-run"     # shows what would change, writes nothing
make review                                 # new mismatches appear here
```

## Edge cases

- Refresh the PMS export before the recheck (CSV adapter), or every notice stays
  `waiting`. `make doctor` shows the export age.
- `waiting` items are not shown in `make review`. They are the agent's, not yours, until
  they become a mismatch.
- A recheck that finds nothing waiting prints `0 items processed`. That is normal.
