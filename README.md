# Inbox OTA AI - "The Matcher"

Reads every Booking.com and Expedia notification email (new booking, change, cancellation, guest message) and matches it to the reservation in your PMS.

Part of the **Inbox Engine pack**: 1 router and 8 agents that share one handoff folder. This one also works alone. Clone it, open Claude Code in the folder, and your Claude walks you through the rest. `make demo` runs the whole loop on invented data with no accounts and no keys.

## What it does

**What it does.** Reads every Booking.com and Expedia notification email (new booking, change, cancellation, guest message) and matches it to the reservation in your PMS. When they agree, it files the notice. When they do not (a cancellation still live in the PMS, dates that differ, a booking that never arrived), it puts the difference in front of your front office.

**What it won't do.** Never changes a booking in your PMS or in the OTA extranet, and never answers a guest through the OTA. Charge disputes and guest messages go to your team. It only reads the notices; it does not replace your channel manager.

**Why it matters.** OTA notices pile up in the reservations inbox and someone checks each against the PMS by hand. The ones that matter are the few that do not match, and they get lost in the pile.

**What to expect.** Every OTA notice matched to its reservation within minutes, and a short list of the mismatches that need a person.

In practice, a pass over the mailbox gives each notice one of five results:

| Result | Meaning | Who sees it |
|---|---|---|
| `ok` | The notice and the PMS agree. | Nobody. It is filed and counted. |
| `waiting` | The booking is not in the PMS yet. The channel manager may lag. | Nobody, for 45 minutes. Then it becomes a mismatch. |
| `mismatch` | They disagree: cancellation still live, other dates, room or total, or a missing booking. | Your front office, in `make review`. |
| `needs_human` | A guest message, a charge dispute, a payment notice, or a notice the agent cannot read. | Your front office, in `make review`. |
| `skipped` | A duplicate, a review notice, or mail that is not from an OTA. | Nobody. |

Example finding: `Booking.com 4567890456 canceled 2 Jun; PMS R-1042 still confirmed`.

## Who it's for

- Hotels that sell through Booking.com, Expedia or both, and get the notices by email.
- A reservations team that checks those notices against the PMS by hand, or does not check them all.
- Any size. A 12-room inn with one mailbox and a 300-room hotel with three mailboxes use the same repo.
- Hotels with a channel manager that sometimes lags, drops a cancellation or changes a date by itself.
- Not for hotels without an OTA channel, and not a replacement for a channel manager: it reads, it does not sync.

It replaces the daily chore of opening each notice, finding the booking in the PMS and comparing the dates by eye. It does not replace the person who fixes the difference.

## How it works

```mermaid
flowchart LR
    M[(Reservations mailbox)] --> I[Intake]
    R[Router handoff files] --> I
    I --> P[Identify OTA, kind, fields]
    P --> X[Match to the PMS reservation]
    X --> C{Compare}
    C -->|agree| OK[Filed]
    C -->|not there yet| W[Waiting, re-check]
    C -->|differ| Q[Review queue]
    W --> C
    Q --> H[Your front office]
```

1. **Intake.** The agent gets its emails one of two ways. With the router running, it reads the router's
   handoff files. Alone, it reads your mailbox itself, read-only. It never marks mail as read, moves it or
   deletes it. `intake.mode: auto` (the default) picks whichever is alive.
2. **Read the notice.** Regexes find the OTA (from the sender domain), the kind of notice and the booking
   number, guest, dates, room and total. A model reads the notice only when the regexes cannot tell the kind
   or a required field is missing.
3. **Match.** The booking number equal to the PMS `external_ref` is an exact match. Without it, the same OTA,
   last name and dates is a strong match. A same-name booking a day apart is only listed as a candidate.
4. **Compare.** New booking: is it in the PMS with the same dates? Change: do dates, room and total agree?
   Cancellation: is the PMS booking canceled? A booking not in the PMS yet waits 45 minutes for the channel
   manager, then becomes a mismatch.
5. **Queue.** Matches are filed. Mismatches, guest messages, disputes and payment notices wait in the review
   queue with a one-line finding.

**Modes.** `shadow` (the default) writes nothing anywhere. `live` only adds one thing: an optional PMS note
that a person approved. Neither mode sends a message to a guest or an OTA.

**What runs when** (from `schedule:` in `config/agent.yaml`; `make schedule ARGS="--all"` prints the snippets):

| Job | Command | Cadence | Model |
|---|---|---|---|
| Match new notices | `python3 tools/run.py --once` | every 5 minutes | only for unclear notices |
| Re-check waiting notices | `python3 tools/run.py --once --job recheck` | every 30 minutes | none |

**Sub-agents.** None. The deeper design is in `docs/how-it-works.md`.

## What you need

| You need | Why | Time |
|---|---|---|
| Python 3.11 or newer | to run the agent | 2 min |
| Claude Code (your own subscription) or an Anthropic API key | for the few notices the regexes cannot read. The demo needs neither. | 5 min |
| The reservations mailbox: address, IMAP host, an **app password** | to read the OTA notices (read-only) | 10 min |
| A reservations export from your PMS as CSV, including the OTA booking number | to match against | 15 to 30 min |
| One example notice of each kind from Booking.com and Expedia | to check the patterns | 10 min |
| Optional: the Inbox Engine router | to share one mailbox with the other agents | 5 min |

About 45 minutes in total, most of it your PMS export and the app password. You do not need an OTA extranet
login, a channel manager API or a key from the OTAs. The agent never touches those.

## Quick start (5 minutes, no credentials)

```bash
git clone https://github.com/th1-ai/inbox-ota-ai
cd inbox-ota-ai
make setup
make demo
```

`make demo` reads 12 invented emails for an invented hotel ("The Marlow House", 120 rooms) and matches them to
an invented PMS export. It runs two passes on a fixed clock: the main job, then the re-check job 50 minutes
later, so you see one notice wait for the PMS and then become a mismatch. You should see this:

```text
Inbox OTA AI demo - sample emails from fixtures/inbound/, sample PMS from fixtures/hotel/

Pass 1 - main job (rehearsal clock 08:40 UTC)
intake: imap  (12 email(s) to look at)
  ok          Booking.com 4567890123 new booking matches R-1001 (exact)
  mismatch    Booking.com 4567890456 canceled 2 Jun; PMS R-1042 still confirmed
  mismatch    Expedia 8801234567 change PMS not updated (R-1088): check-in 5 Jul in the notice, 3 Jul in the PMS; check-out 8 Jul in the notice, 6 Jul in the PMS; total USD 1,020.00 in the notice, USD 960.00 in the PMS
  needs_human Expedia 8801239999 charge dispute (PMS R-1090): front office
  waiting     Booking.com 4567890999 new booking not in the PMS yet: waiting 25 more min for the channel manager
  ok          Booking.com 4567890777 new booking matches R-1007 (strong)
  ok          Expedia 8801235555 change matches R-1095 (exact)
  needs_human Booking.com 4567890321 guest message (PMS R-1055): answer it in the extranet
  skipped     Booking.com 4567890123 duplicate notice (already filed from the email received 2026-06-02T07:58:00Z)
  skipped     ignored: newsletter (List-Unsubscribe): "Spring marketing tips for hotels" from deals@news.example.com
  ok          Booking.com 4567890654 cancellation matches R-1061 (canceled)
  skipped     ignored: sender example.com is not an OTA domain (ota.sender_domains): "Question about parking" from dana.whitfield@example.com

Pass 2 - recheck job (rehearsal clock 09:30 UTC): notices that were waiting for the PMS
  mismatch    Booking.com 4567890999 new booking not in the PMS after 70 min

Where things stand now:
  needs a person : 5
  filed, no action: 7  (matched, duplicates, mail that is not an OTA notice)
  still waiting  : 0

Nothing was sent or changed: this agent only reads notices. mode is shadow and the agent has no send step.
Next: `make run ARGS="--provider mock"` puts the same findings in your own queue and
`make review` shows them. Then read workflows/10-match.md.

DEMO OK — 12 items processed, 0 drafted, 0 sent (shadow)
```

What that shows:

- Four notices matched and were filed without a person (`ok`). One of them was read by the model fallback
  (the notice written as a paragraph), one was a Spanish cancellation.
- A cancellation that the PMS still shows as live, and a change the PMS does not have yet, are mismatches.
- A guest message and a charge dispute are `needs_human`. The agent does not answer either.
- A booking missing from the PMS first `waiting`, then `mismatch` after the 45-minute grace window.
- A duplicate notice, a newsletter and a guest question were skipped.
- Nothing was sent and nothing was changed. This agent has no send step.

Next, put the same findings in your own queue and look at them:

```bash
make run ARGS="--provider mock"
make review
make report
```

The demo itself uses its own database (`data/demo/demo.db`) and never touches a shared handoff folder, so it
is safe to run as often as you like. `make test` runs the tests.

## Set up with Claude Code

Open Claude Code in this folder and paste one prompt per phase. Your Claude reads `CLAUDE.md` first, then the
workflow named in the prompt, and does the steps with you. Answer its questions; it asks before anything
that needs your decision. It never needs a password pasted into the chat: secrets go in `.env`.

**Phase 1: install and see it work** (`workflows/00-setup.md`, steps 1 and 2)

```text
Read CLAUDE.md and workflows/00-setup.md. Run steps 1 and 2: make setup, then make demo.
Explain the demo output to me in plain words, and tell me what each of the five results means.
```

**Phase 2: connect the mailbox** (`workflows/00-setup.md`, step 3)

```text
Follow step 3 of workflows/00-setup.md to connect our reservations mailbox. Our provider is <Gmail / Microsoft 365 /
other>. Tell me exactly how to create an app password, and what to put in .env. Do not ask me to paste the password
in this chat. Then run make doctor and fix the mailbox line.
```

**Phase 3: connect the PMS export** (`workflows/00-setup.md`, step 4)

```text
Follow step 4 of workflows/00-setup.md. Our PMS is <name>. Tell me how to export reservations to CSV with the
OTA booking number in a column, where to save the file, and how to refresh it every few hours. Then run make doctor.
```

**Phase 4: check the patterns on our real notices** (`workflows/00-setup.md` step 5, and `workflows/10-match.md`)

```text
I will forward one Booking.com notice and one Expedia notice of each kind (new, change, cancellation). Read their
sender and subject lines, compare with ota.sender_domains and ota.patterns in config/agent.yaml, and change the
config where it does not match. Then run make run ARGS="--dry-run" and show me what it found.
```

**Phase 5: first real pass and review** (`workflows/10-match.md`, `workflows/80-review.md`)

```text
Run make run. If it asks a question (exit code 3), answer it as CLAUDE.md describes and run again. Then show me
the review queue in plain language: one line per finding, what it means, what I would do in the PMS.
```

**Phase 6: schedule it** (`workflows/20-recheck.md`)

```text
Run make schedule ARGS="--all" and install both jobs on this computer. Explain what each does. Check
data/logs/cron.log after the next run.
```

**Phase 7: go live, when the front office trusts the findings** (`workflows/90-go-live.md`)

```text
Walk me through workflows/90-go-live.md. Tell me which boxes of the checklist are not ticked yet. Do not switch
the mode yourself.
```

**Phase 8 (only with the router): share one mailbox** (`workflows/00-setup.md`, step 6)

```text
Run python3 tools/handoff.py status. If the shared folder is not set up, tell me what to do. Explain the
difference between intake modes auto, handoff and imap for our setup.
```

## Connect your systems

Each connector has a status: **built** (tested against the real API), **universal** (works with any provider
through a standard protocol or file) or **stub** (interface only). Run `make doctor` any time to see what works.
The full recipes are in `docs/integrations.md`.

### Email: IMAP (universal)

Reads the OTA notices from one or several mailboxes. Works with any provider that offers IMAP (Gmail, Microsoft 365,
Fastmail, your own server). Read-only: it never marks mail as read, moves it or deletes it. Set
`systems.email.adapter: imap` in `config/hotel.yaml`, list the mailboxes in `config/agent.yaml` under `mailboxes:`,
and put an **app password** in `.env`:

```text
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=
IMAP_HOST=imap.example.com
IMAP_PORT=993
```

A second mailbox gets its own prefix (`env_prefix: "SALES_"`, then `SALES_EMAIL_PASSWORD`, `SALES_IMAP_HOST`). Test with
`make doctor`: one `mailbox <name>` line per mailbox. This agent never sends email, so SMTP settings are not used.

### PMS: CSV export (universal)

Save a reservations export as `data/imports/reservations.csv`. The column that matters most is the OTA booking
number (`external_ref`). The columns and a full example (`fixtures/imports/reservations.csv`) are in
`docs/integrations.md`. Set `systems.pms.adapter: csv`. Refresh the file at least every 6 hours: an older file
holds every check as `waiting` and the run says why. A missing file stops the run on purpose. Test with `make doctor`
(the `pms export` line shows the age).

### PMS: Cloudbeds (built, optional)

Reads reservations live and needs no export. Needs an OAuth app: `CLOUDBEDS_CLIENT_ID`, `CLOUDBEDS_CLIENT_SECRET`,
`CLOUDBEDS_REFRESH_TOKEN`, `CLOUDBEDS_PROPERTY_ID` in `.env`. Other systems: use the CSV export, or ask your Claude to
implement the adapter (`docs/integrations.md`, "Implement your own"). Anything not named here is a **stub**.

### The handoff folder (universal, optional)

A shared folder on disk (`handoff.dir`, default ../inbox-handoff) that the router and the other Inbox Engine agents use.
`python3 tools/handoff.py init` creates it and `python3 tools/handoff.py status` shows what is queued. Without it this
agent reads the mailbox itself.

### Not connected

OTA extranets (Booking.com, Expedia), payments, WhatsApp, Sheets and every other system are not used by this agent. It
does not log in to an OTA and does not need a key from one.

## Run it

```bash
make run                         # one pass over new OTA notices
make run ARGS="--dry-run"        # compute and print, write nothing
make run ARGS="--limit 5"        # at most 5 emails per mailbox
make run ARGS="--job recheck"    # re-check notices that were waiting for the PMS
make watch                       # keep running every 5 minutes until you stop it
make review                      # what waits for a person
make report                      # totals, speed, model use
```

If `llm.provider` is `interactive` and a notice needs the model, the run stops with exit code 3 and parks a question
in `data/pending/`. That is not an error. Your Claude answers it (`CLAUDE.md` says how) and you run the same command
again. The default provider `interactive` costs nothing extra: it uses your open Claude Code session.

### The review queue

```bash
make review
python3 tools/review.py show <id>
python3 tools/review.py approve <id> --note "fixed in the PMS"
python3 tools/review.py reject <id> --reason "false alarm"
```

There is no message to edit or send. A person fixes the PMS or answers in the OTA extranet, then records it:
`approve` means "I dealt with it", `reject` means "false alarm". Details: `workflows/80-review.md`.

### Schedule it

`make schedule ARGS="--all"` prints one snippet per job in `schedule:`. On a Linux box or a Mac that stays awake,
paste the cron lines into `crontab -e`. The paths below are examples; yours are filled in for you:

```text
# job: main  cadence: */5 * * * *  (from config/agent.yaml schedule.main)
*/5 * * * * cd /home/hotel/inbox-ota-ai && /home/hotel/inbox-ota-ai/.venv/bin/python tools/run.py --once >> /home/hotel/inbox-ota-ai/data/logs/cron.log 2>&1

# job: recheck  cadence: */30 * * * *  (from config/agent.yaml schedule.recheck)
*/30 * * * * cd /home/hotel/inbox-ota-ai && /home/hotel/inbox-ota-ai/.venv/bin/python tools/run.py --once --job recheck >> /home/hotel/inbox-ota-ai/data/logs/cron.log 2>&1
```

For macOS launchd or Linux systemd use `make schedule ARGS="--all --target launchd"` or `--target systemd`.
`scheduler/crontab.example` has the same two lines with placeholders. Change a cadence in `config/agent.yaml`, never in
the crontab alone, so the two cannot drift.

### Subscription or API

The agent asks a model rarely, so either works. **Your Claude Code subscription** (`interactive` or `claude-code`) is a
flat monthly cost. A personal Pro or Max subscription is meant for interactive use, and Anthropic's usage policy and rate
limits apply to automated use: a few scheduled runs a day is normal, a busy inbox around the clock is not. **The Anthropic
API** (`anthropic`, with `ANTHROPIC_API_KEY`) is pay per token with clear terms for automated use. Start on the subscription;
move to the API if volume grows. Read the terms and decide for yourself.

## Go live

Shadow mode is safe to run for as long as you like. For this agent, going live changes one thing: an approved PMS note can
be written. It never sends a message to a guest or an OTA, in either mode. The checklist is in `workflows/90-go-live.md`.
In short:

- [ ] At least 20 real OTA notices were processed, and your front office read the findings for a week and agrees with them.
- [ ] `make doctor` shows no FAIL line.
- [ ] The PMS export refreshes on a schedule (or a live PMS adapter is set).
- [ ] Both scheduled jobs run (`data/logs/cron.log`).
- [ ] If `ota.add_pms_note` is on: you looked at the "apply by hand" list in `data/exports/pms_writes.csv` once.

The switch:

```bash
python3 tools/review.py stale      # clears anything approved during shadow, so nothing old is written
# then edit config/hotel.yaml: mode: live
make run ARGS="--dry-run"
make run
```

The kill switch is the same line the other way: `mode: shadow`. Writes stop at once and the review queue stays.
To stop reading mail too, remove the scheduled jobs. Going live is your decision, never your Claude's.

## Guardrails and safety

The full text is in `docs/safety.md`. The short version:

**Never does.**
- Writes to a guest, an OTA relay address or an OTA extranet. It does not log in to either.
- Changes or cancels a booking in the PMS or an extranet.
- Decides a dispute, a refund or a payment.
- Marks mail as read, moves it or deletes it. The mailbox stays your team's.
- Treats a missing or old PMS file as fresh. It stops, or waits, and says why.
- Writes anything in `shadow` mode, approved or not. `autonomy` is locked to `draft`.

**Always a person.** A cancellation still live in the PMS. Dates, room or total that differ after a change. A new booking
missing after the grace window. Every guest message, charge dispute and payment notice. A notice with no booking number or
a kind the model is unsure of. A notice that cannot be checked because the export is too old.

**Data handling.** Everything stays in `data/` on your machine (gitignored). There is no cloud service behind this repo and
no telemetry. The model, if you use one, sees only the single notice that needed it, never the whole mailbox. Card numbers and
IBANs are masked before anything is stored, logged or sent to a model (`core/redact.py`), and no setting turns that off.
`privacy.retention_days` (365) sets how long items stay.

**GDPR, in short.** You are the controller. Your model provider, if you use one, is a processor for those few notices: record
it in your register. To erase a guest, delete their rows from `data/agent.db`, their files in `data/attachments/`, and their
files in the handoff folder. This is a practical summary, not legal advice.

**AI disclosure.** The EU AI Act (Article 50) asks that a person is told when they talk to an AI system. This agent never talks
to a guest, so there is no guest-facing line to add. The findings are for your staff.

**If something goes wrong.** Set `mode: shadow`. Remove the schedule. Run `make doctor`. Read `data/logs/*.jsonl`, which has every
decision with its run id.

## Sub-agents in this repo

None. Inbox OTA AI is one agent with one loop (`workflows/10-match.md`) and one recheck job (`workflows/20-recheck.md`). The
other Inbox Engine agents (`inbox-router-ai`, `inbox-enquiry-ai`, `inbox-groups-ai`, `inbox-events-ai`, `inbox-changes-ai`,
`inbox-concierge-ai`, `inbox-follow-up-ai`, `inbox-invoices-ai`) are separate repos that share the handoff folder. See "About".

## Customizing

Everything a hotel tunes is in `config/agent.yaml` under `ota:`. You change config, not code. After a change, run `make test`
and `make run ARGS="--dry-run"`.

| Knob | What it does | Default |
|---|---|---|
| `ota.sender_domains` | Only mail from these domains is accepted (a subdomain also matches). | Booking.com and Expedia domains, plus the demo ones |
| `ota.sources` | Which domain belongs to which OTA. | `booking`, `expedia` |
| `ota.patterns.<ota>.subject.<kind>` | Regexes that decide the notice kind from the subject, then the first 3 body lines. | English and Spanish |
| `ota.patterns.<ota>.fields.<field>` | One capture group each: booking number, guest, dates, room, total. | English and Spanish labels |
| `ota.kind_order` | The first kind that hits wins. | dispute first, new last |
| `ota.grace_minutes` | How long a new or changed booking may be missing from the PMS. | 45 |
| `ota.max_export_age_hours` | A CSV export older than this holds every check as `waiting`. | 6 |
| `ota.stale_escalate_hours` | Still stale after this, the notice goes to a person. | 24 |
| `ota.date_tolerance_days` | Check-in distance for a `candidate` match. | 1 |
| `ota.room_aliases` | OTA room name to your PMS room name. | none |
| `ota.add_pms_note` | Propose a note on the PMS booking for a matched notice. | `false` |
| `ota.llm_min_confidence` | Below this the model's kind answer goes to a person. | 0.6 |
| `mailboxes` | The mailboxes to read, each with its own `env_prefix`. | one |
| `intake.mode` | `auto`, `handoff` or `imap`. | `auto` |
| `handoff.*` | The shared folder and its timings. | ../inbox-handoff |

**Add a pattern.** Say Booking.com starts sending "Booking cancelled by guest" with two l's. Add `'cancell?ed'` to
`ota.patterns.booking.subject.canceled`. Say Expedia labels the booking number "Trip ID". Add
`'trip\s*id\s*[:#]?\s*(\d{8,12})'` to `ota.patterns.expedia.fields.ota_ref`.

**Add a language.** Add the words to the same lists, for example `'annulation'` under `canceled`, and the labels
(`arrivée`, `départ`) under `check_in` and `check_out`. Month names in English and Spanish are understood by `tools/ota_parse.py`.
For another language, ask your Claude to add the month names there and a test.

**The prompts.** `prompts/classify_notice.md` and `prompts/extract.md` are plain markdown you can edit. They only ask the model to
read a notice, never to write one. `knowledge/property.example.md` (copy it to `knowledge/property.md`) gives the model your room names.

**Another PMS.** Use the CSV export, or ask your Claude to implement the adapter (`docs/integrations.md`, "Implement your own").
The agent only needs `list_reservations`.

## Troubleshooting and FAQ

The full table is in `workflows/99-troubleshooting.md`. The common ones:

**Everything shows "not in the PMS".** The PMS export lacks the OTA booking number, or it is in a column the agent does not read.
Export it into `external_ref`. Also check that `ota.source_names` words appear in the PMS `source` column.

**`make doctor` fails on "hotel identity".** The hotel name is still the sample. Set the real name in `config/hotel.yaml`.

**A notice was skipped as "not an OTA domain".** Add the real sender domain to `ota.sender_domains`.

**The run exits with code 3.** Not an error. The `interactive` provider parked a question in `data/pending/`. Answer it and run again.

**`handoff folder ../inbox-handoff not found: run inbox-router-ai setup or set intake.mode: imap`.** `intake.mode` is `handoff` but the
folder is missing. Run the router setup, create it with `python3 tools/handoff.py init`, or set `intake.mode: auto`.

**Does it work without the router?** Yes. Alone, it reads the mailbox itself.

**Can it answer a guest message?** No. Guest messages go to your team. The OTAs' relay addresses are never written to.

**What if the PMS is slow to get a booking?** A new booking waits 45 minutes (`ota.grace_minutes`) before it counts as a mismatch.

**Will it change my PMS?** No. With `ota.add_pms_note: true` it proposes a note, a person approves it, and only in live mode is it written.
With the CSV adapter it is appended to `data/exports/pms_writes.csv` for a person to apply by hand.

**How do I start over?** `make clean` deletes the database, logs and parked questions. It keeps `data/imports/`, `config/` and `.env`.

## Measuring the benefit

Count for one normal week before you switch it on: how many OTA notices arrive, how many minutes your team spends checking them,
and how many mismatches were found and how late. After a month, compare with `make report`:

```bash
make report
python3 tools/report.py --since 2026-06-01
python3 tools/report.py --json
```

It shows notices checked by OTA and kind, how each ended, the kinds of mismatch, the average minutes from arrival to check, how many
notices needed the model, what still waits for a person, and the model calls. It does not estimate your savings: you bring the minutes per manual
check from your own week of counting. `docs/benefits.md` has the honest caveats: stale exports, OTA format changes, and a quiet month.

## About

Inbox OTA AI is built by TH1 ([th1.ai](https://th1.ai)), who build and run AI agents for hotels. It is released under the MIT license
(`LICENSE`). Want it set up and run for you? Say hello at [th1.ai](https://th1.ai).

### Other agents in the pack

This repo is part of the Inbox Engine pack: 1 router and 8 agents that share one handoff folder
(contract inbox-handoff/1, implemented in `tools/handoff.py`). Each repo also works on its own.

| Repo | Job |
|---|---|
| [inbox-router-ai](https://github.com/th1-ai/inbox-router-ai) | reads every mailbox and hands each email to the right agent |
| [inbox-enquiry-ai](https://github.com/th1-ai/inbox-enquiry-ai) | answers rate and availability emails with a priced quote draft |
| [inbox-groups-ai](https://github.com/th1-ai/inbox-groups-ai) | turns group and corporate requests into priced group quotes |
| [inbox-events-ai](https://github.com/th1-ai/inbox-events-ai) | drafts wedding and meeting proposals |
| [inbox-changes-ai](https://github.com/th1-ai/inbox-changes-ai) | date changes, cancellations and small booking edits, policy checked first |
| [inbox-concierge-ai](https://github.com/th1-ai/inbox-concierge-ai) | pre-arrival requests: transfers, tables, special occasions |
| [inbox-follow-up-ai](https://github.com/th1-ai/inbox-follow-up-ai) | follows up quotes nobody answered, on day 2 and day 5 |
| [inbox-invoices-ai](https://github.com/th1-ai/inbox-invoices-ai) | routes supplier bills to accounts |

**How they connect.** Clone the repos side by side in one parent folder, so that
inbox-router-ai, inbox-enquiry-ai and the others sit next to each other. They all default to the
same shared folder, inbox-handoff next to them (`handoff.dir` in `config/agent.yaml`), which the
router creates with its own handoff-init step. The router writes work there and each agent takes its
own share. When the router is not running, an agent falls back to its own intake (`intake.mode: auto`).

**Changelog.** 0.1.0: first release. Booking.com and Expedia notices matched to the PMS by CSV export (or Cloudbeds), English and Spanish
patterns, a model fallback for unclear notices, a recheck job, the review queue, optional PMS notes, and the shared handoff folder
(inbox-handoff/1) in both intake modes.
