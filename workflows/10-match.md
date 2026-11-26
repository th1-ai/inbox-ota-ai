# 10 - Match OTA notices to the PMS

**Objective.** Read each new Booking.com or Expedia notice in the reservations
mailbox, find its reservation in the PMS, and say whether the two agree. Put every
difference in front of the front office. Read-only: no guest message, no PMS or
extranet write.

**Command.** `make run` (one pass). `make watch` keeps running. The schedule runs
it every 5 minutes.

## What one pass does

1. **Intake.** `tools/intake.py` picks the source (`intake.mode`). `handoff`: claim
   files from `queue/ota/` that the router wrote. `imap`: read the mailbox(es)
   read-only, drop auto mail, own mail and newsletters, and accept only senders in
   `ota.sender_domains`. `auto` uses the router while its heartbeat is fresh. The
   pass prints `intake: handoff` or `intake: imap`.
2. **Identify the OTA** from the sender domain (`ota.sources`).
3. **Classify the notice** with the subject patterns: new, modified, canceled,
   guest_message, dispute, payment, review, other. No pattern hit: the model reads it
   (`classify_notice`). If it is under `ota.llm_min_confidence` the notice goes to a person.
4. **Parse** booking number, guest, dates, room, total with the field patterns. A
   required field missing: the model reads it (`extract`). Still no booking number:
   `needs_human`, "open it in the extranet".
5. **Dedup** on OTA, booking number, kind and a hash of the body. A repeat is `skipped`.
6. **Match**, first hit wins: `exact` (booking number equals `external_ref`), `strong`
   (this OTA, same last name, same dates), `candidate` (same last name, check-in within a
   day: listed, never trusted), `missing`.
7. **Compare** by kind (the table below) and **queue**.

| Notice | Agrees | Result |
|---|---|---|
| new | PMS has it, dates equal | `ok` (filed, nobody needs to look) |
| new | PMS does not have it | `waiting` for `ota.grace_minutes`, then `mismatch: not in PMS` |
| modified | dates, room or total differ | `mismatch: PMS not updated`, each difference named |
| canceled | PMS status is not canceled | `mismatch: still live in PMS` |
| canceled | PMS has no such booking | `ok`, nothing to cancel |
| guest_message | any | `needs_human`: answer it in the extranet |
| dispute, payment | any | `needs_human`: "charge question: front office" |
| review, other | any | `skipped` |

A CSV export older than `ota.max_export_age_hours` holds every check as `waiting` and the
run says "PMS export is N h old: refresh data/imports/reservations.csv". After
`ota.stale_escalate_hours` the notice goes to a person instead.

## Check the result

```bash
make review                      # what needs a person
python3 tools/review.py show <id>
make report                      # totals, how long matching took, model use
```

A good pass: no traceback, the summary line has non-zero `processed`, every finding
is one line a colleague can check against the email.

## Tuning the patterns

Everything an OTA might change is in `config/agent.yaml` under `ota:`:

- `patterns.<ota>.subject.<kind>`: regexes on the subject (then the first 3 body lines).
- `patterns.<ota>.fields.<field>`: one capture group each; body first, then subject.
- `room_aliases`: OTA room name to your PMS room name.
- `grace_minutes`: how long the channel manager may lag.

After any change run `make test` and `make run ARGS="--dry-run"`. Add a Spanish, French
or other-language subject by adding its words to the same lists.

## Edge cases

- Some notices say only "log in to see the details". They match on the booking number alone
  and the result says so (a note on the finding).
- Two mailboxes may receive the same notice. The first agent to claim it wins
  (`claims/` in the shared folder); the other logs "claimed by ..." and skips it.
- An email in a language that is not in `hotel.languages` is still matched: this agent
  writes no guest text, so the language rule does not apply. Summaries are English.
- Never reply to an OTA relay address. This agent cannot.

Next: `workflows/20-recheck.md` for waiting notices, `workflows/80-review.md` for findings.
