# 80 - Work the review queue

**Objective.** Take every finding the agent put in front of the front office,
decide it, and record the decision. This agent writes no message to guests, so there
is nothing to edit or send. A person fixes the PMS or answers in the OTA extranet, then
marks the finding.

**Command.** `make review` lists what waits. Everything else is `python3 tools/review.py`.

## Steps

1. List the queue:

   ```bash
   make review
   ```

   Each line is `id, status, finding`. Use the first 6 characters of an id.
2. Open one:

   ```bash
   python3 tools/review.py show <id>
   ```

   It shows the notice (OTA, kind, booking number), the match, the PMS reservation,
   each difference ("check-out 8 Jul in the notice, 6 Jul in the PMS") and the history.
   Summarize it for the hotel in plain words; do not paste raw JSON.
3. The person acts in their own systems: corrects the PMS, or answers the guest in the
   extranet. This agent cannot do either.
4. Record the decision:

   ```bash
   python3 tools/review.py approve <id> --note "fixed in the PMS"
   python3 tools/review.py reject <id> --reason "false alarm: the booking was moved by phone"
   ```

   `approve` means "I dealt with it". `reject` means "false alarm or wrong match"; the
   reason is kept. Both rewrite the handoff done file when the notice came through the router.

## What the finding kinds mean

| Finding | Usual action |
|---|---|
| `canceled ...; PMS ... still confirmed` | Cancel the booking in the PMS (check the cancellation policy first). |
| `change PMS not updated` | Apply the change in the PMS. |
| `new booking not in the PMS after N min` | Check the channel manager; add the booking by hand if needed. |
| `possible PMS bookings: ...` | The booking number matched nothing. Find the right booking and fix its number. |
| `guest message` | Answer in the extranet. |
| `charge dispute`, `payment notice` | Front office or accounting handles it in the OTA's partner site. |

## Optional PMS notes

When `ota.add_pms_note: true`, a matched notice becomes a `pending_review` item with a
proposed note ("[OTA booking new 4567890123 matched 2026-06-02]"). `approve` OKs it and
`python3 tools/review.py send` writes it. In the CSV adapter the note lands in
`data/exports/pms_writes.csv` for a person to apply; it never reaches the PMS by itself.

## Shadow mode

In `mode: shadow` nothing is written, approved or not. `approve` is recorded, and
`send` prints `blocked ... mode is shadow` and keeps the approval. Before go-live,
`python3 tools/review.py stale` clears the shadow-era queue (see `workflows/90-go-live.md`).

## Edge cases

- Do not approve a finding you did not deal with: `approve` is the only record that
  someone looked.
- An item you approved by mistake: `python3 tools/review.py reject <id>` is allowed
  until `send` has claimed it.
- A queue that grows faster than it clears: lower the noise first. Check `ota.patterns`
  (a wrong kind) and the PMS export freshness before blaming the agent.
