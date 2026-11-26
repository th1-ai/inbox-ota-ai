# How Inbox OTA AI works

Inbox OTA AI ("The Matcher") reads Booking.com and Expedia notification emails and matches
each one to the reservation in your PMS. When they agree it files the notice. When they do not,
it puts the difference in front of your front office. It is part of the Inbox Engine pack:
it works alone, or fed by the router through the shared `inbox-handoff/1` folder.

**Deterministic decisioning, a model only for the gaps.** Regexes read the notice. Rules decide.
A model is asked in two cases only: the regexes cannot tell what kind of notice it is
(`classify_notice`), or a required field is missing (`extract`). It never writes text. There is
no guest draft in this agent.

## The loop

```mermaid
flowchart TD
    A[Intake] -->|imap mode| B[Read mailbox read-only<br/>prefilter + OTA domain gate]
    A -->|handoff mode| C[Claim files in queue/ota/]
    B --> D[Identify OTA by sender domain]
    C --> D
    D -->|not an OTA| X[skipped, or returned to the router]
    D --> E[Classify kind: subject patterns, else model]
    E --> F[Parse fields: regex, else model for the gaps]
    F -->|no booking number| H[needs_human]
    F --> G{Duplicate?<br/>ota, ref, kind, body hash}
    G -->|yes| X
    G -->|no| M[Match: exact, strong, candidate, missing]
    M --> V[Compare by kind]
    V -->|agree| OK[ok: filed, skipped]
    V -->|not in PMS yet| W[waiting]
    W -->|recheck job| V
    V -->|differ| MM[mismatch: needs_human]
    V -->|message, dispute, payment| H
    OK --> L[(items, ota_notices, ota_matches, events)]
    MM --> L
    H --> L
    L --> R[make review: a person decides]
    L -->|handoff mode| DN[done/ota/ file]
```

## What runs when

| Workflow | Command | Cadence (`schedule:`) | Provider |
|---|---|---|---|
| Match new notices | `tools/run.py --once` | every 5 minutes | `mock` in the demo; `interactive`, `claude-code` or `anthropic` for the fallback only |
| Re-check waiting notices | `tools/run.py --once --job recheck` | every 30 minutes | none (no model) |
| Review findings | `tools/review.py` | when a person has time | none |
| Report | `tools/report.py` | on demand | none |

`make schedule ARGS="--all"` prints one scheduler snippet per job from that block.

## Intake: two ways, one item

`intake.mode` (`config/agent.yaml`) chooses: `auto` uses the router's files while its heartbeat is
younger than `handoff.router_stale_minutes`, otherwise the agent reads the mailbox itself. Both ways
build the same item: `source = "email"`, `external_id = dedup_key`, with the same fields. A double
feed cannot make a second item, and `tests/test_ota_handoff.py` proves it. `tools/handoff.py` is the
only code that touches the folder: atomic writes, exclusive claims, nothing on `--dry-run`.

## The match ladder and the compare rules

First hit wins: **exact** (OTA booking number equals `external_ref`, or `id`), **strong** (PMS source is
this OTA, same last name with accents and case folded, same check-in and check-out), **candidate**
(same last name, check-in within `ota.date_tolerance_days`: listed, never trusted), **missing**.

Each result is one line a colleague can check: "Booking.com 4567890456 canceled 2 Jun; PMS R-1042 still
confirmed". The table of outcomes is in `workflows/10-match.md`.

## Data model

| Table | Holds |
|---|---|
| `items` (core) | one row per email: payload (email), intent (= kind), confidence, draft (the finding), review status |
| `ota_notices` | one row per parsed notice: OTA, kind, booking number, guest, dates, room, total, `parsed_by` (`regex` or `llm`), body hash. Unique on (ota, ota_ref, kind, body_hash) |
| `ota_matches` | one row per notice: reservation, match level, result, differences, summary, `recheck_count` |
| `events` (core) | every decision and every model call with its token use |
| `runs` (core) | one row per pass, with its counters |

The `draft` of an item is a finding (`kind: mismatch_report` or `match_report`), never a message.

## Idempotency and resumability

- `(source, external_id)` is unique: an email is one item however often it is read.
- A notice that `waiting` stays `new`, with a row in `ota_notices` and `ota_matches`: the main pass skips
  it, the recheck job settles it.
- The kind and the extracted fields are cached on the item (`_kind`, `_extract`) the moment they resolve.
  With the `interactive` provider a later question can pause after an earlier one was answered; the retry
  resumes at the paused stage and does not ask again (`tests/test_ota_engine.py`).
- The dedup row (`ota_notices`) is written only after every stage that can pause.
- Claims in `claims/<dedup_key>.json` use an exclusive create; a handoff claim is an `os.rename`.
- A claimed handoff file the agent did not finish (a pause, a crash) is resumed by the next pass, not lost.
- `--dry-run` writes no items, notices, matches, claims or handoff files; it may leave a `runs` row marked
  `dry_run`. Duplicates inside one dry-run pass are still seen.
- No sequence number is used by this agent. (`store.next_sequence` is for the agents that number quotes.)

## Design decisions (where the spec was silent or chose)

1. **No LLM gate.** The shared prompt `gate.md` is not used. Accepting a notice is a deterministic domain check
   (`ota.sender_domains`), as the spec says; `intake.gate_confidence` stays in config for the shared contract.
2. **`candidate` is a finding.** A candidate match is never an automatic match. For new or changed bookings it waits
   through the grace window like `missing`, then becomes a mismatch that lists the candidate ids. For a cancellation
   it is a mismatch at once.
3. **A cancellation with no booking in the PMS is `ok`.** There is nothing live to cancel. A typo in the booking number
   would hide here; the finding notes "no reservation found".
4. **`waiting` is an item that stays `new`.** The core state machine has no waiting state. `new` is skipped by the main pass
   (a notice row exists) and is not in the review queue. The handoff done file says `skipped` with "waiting: ..." and is
   rewritten when the notice settles.
5. **Stale CSV export.** An export older than `ota.max_export_age_hours` holds checks as `waiting`; after
   `ota.stale_escalate_hours` the notice becomes `needs_human`. A missing export file stops the run (exit 1) instead of
   calling everything a mismatch.
6. **PMS notes.** With `ota.add_pms_note: true`, a matched notice becomes `pending_review` with a proposed note instead of
   `skipped`, so a person can approve it and `tools/review.py send` can write it through the guard.
7. **`drafted` in the summary line** counts proposed PMS notes. It is 0 by default: this agent drafts nothing else.
8. **Fixture folder.** Sample emails are in `fixtures/inbound/` (the mock mailbox reads that folder) and handoff files in
   `fixtures/handoff/`.
9. **Model answers are keyed by the email.** The mock provider finds `fixtures/expected/<task>/<id>.json` where `<id>` is the
   Message-ID local part, for example `ota-06-prose-new`.
10. **Mail extension.** `factory/core` already provides attachments, headers and per-mailbox prefixes, so no `inbox_mail.py`
    subclass is needed.
11. **Language.** The agent writes no guest text, so the reply-language rule does not apply. Staff-facing findings are in
    English. Subject and field patterns ship in English and Spanish.
