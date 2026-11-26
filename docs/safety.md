# Guardrails and safety

Inbox OTA AI reads the notification emails that Booking.com and Expedia send you and
compares each with your PMS. It is the lowest-risk agent in the family: it has no
message to a guest and no write to an OTA. Everything below is built in. The page says
what the agent does and what is left for you to decide.

## What it can and cannot touch

| Thing | What the agent does |
|---|---|
| Your mailbox | Reads it, read-only. It never marks mail as read, moves it or deletes it. |
| A guest | Nothing. It never writes to a guest, through email or through an OTA. |
| An OTA extranet | Nothing. It never logs in and never answers a guest message. |
| Your PMS | Reads. It writes only an optional note, and only after a person approves it (`ota.add_pms_note`, default off). |
| Payments | Nothing. A charge dispute or payment notice goes to a person. |

`autonomy` in `config/agent.yaml` is locked to `draft`: a value of `send` stops the run
with one readable line. This is not a switch you can turn on.

## The two modes

| Mode | What happens |
|---|---|
| `shadow` (default) | The agent reads, matches and queues findings. It writes **nothing**: not a PMS note, not a message. Approving a finding records your decision only. At go-live, `python3 tools/review.py stale` clears that shadow-era queue. |
| `live` | An approved PMS note can be written (`python3 tools/review.py send`). Everything else is unchanged. |

`mode` lives in `config/hotel.yaml`. It is a global kill switch: set it back to `shadow`
and every write stops at once. Every write goes through `core/review.py:assert_write_allowed`.
There is no second path.

- `make run ARGS="--dry-run"` computes and prints, and writes no item, notice, match,
  claim or handoff file, even in live mode. It may leave a `runs` row marked `dry_run`,
  the database file itself, and (with the `interactive` provider) a parked prompt in `data/pending/`.
- `review.require_approval_for` lists the actions that always need a person. Keep `pms_write` in it.

## The review queue

```bash
make review                               # what waits for a person
python3 tools/review.py show <id>
python3 tools/review.py approve <id> --note "fixed in the PMS"
python3 tools/review.py reject <id> --reason "false alarm"
```

An item moves `new -> needs_human` (or `pending_review` for a PMS note) and waits. Only
`tools/review.py` writes `approved` or `rejected`. A notice that agrees with the PMS is
filed as `skipped` and nobody is told. A notice waiting for the channel manager stays `new`
and is not in the queue until it settles (`workflows/20-recheck.md`).

## Escalation rules (always a person)

- A booking in the OTA notice that the PMS still shows live after a cancellation.
- Dates, room type or total that differ after a change.
- A new booking missing from the PMS after `ota.grace_minutes`.
- Any guest message, charge dispute or payment notice.
- A notice with no booking number, or a kind the model is not sure about (`ota.llm_min_confidence`).
- A PMS export older than `ota.stale_escalate_hours` when a notice cannot be checked.

## What the agent will not do

- Write to a guest, an OTA relay address or an extranet.
- Change or cancel a booking in the PMS or an extranet.
- Decide a dispute, a refund or a payment.
- Invent a fact. The model fallback is asked only to copy fields out of the email; an
  unreadable field is `null`, and a notice it cannot read goes to a person.
- Run on a stale or missing PMS file as if it were fresh. A missing `reservations.csv` stops
  the run; an old one holds every result as `waiting`.

## The shared handoff folder

When the router feeds this agent, the folder `inbox-handoff/` holds internal state only:
claims, queue files, done files. Writing them is not sending, so they are written in
`shadow` mode too. The agent keeps its own files only; it never edits another agent's.
Nothing in the folder is a guest message.

## Data handling

**What leaves your machine.** With `llm.provider: anthropic` or `claude-code`, the model
fallback (`classify_notice`, `extract`) sends the one notice's text to Anthropic. Most
notices never reach the model: regexes read them. With `mock` or `interactive`, nothing
leaves the machine.

**What is stored.** Everything lives in `data/` inside this folder: `agent.db` (SQLite),
`logs/*.jsonl`, `attachments/`, `exports/`. `data/` is gitignored. There is no cloud
service behind this repo and no telemetry.

**Card numbers are redacted on the way in.** Every email body passes through
`core/redact.py` before it is stored, logged or put in a prompt or a handoff file. Card
numbers (valid prefix and checksum) and IBANs are masked. Nothing in config turns this off.

**Retention.** `privacy.retention_days` (default 365) is how long processed items stay in the
database. `handoff.retention_days` (30) is how long claims and done files stay in the shared
folder (`python3 tools/handoff.py sweep`).

## GDPR, in practice

- **You are the controller.** The software runs on your machine, on your data. TH1 does not receive it.
- **Your model provider is a processor** for the few notices that need the fallback. Record it in
  your processing register.
- **Minimisation.** The agent reads OTA notices only. Mail from any other sender is skipped and
  its body is not analysed.
- **Erasure.** To delete a guest: remove their rows from `data/agent.db` and the matching files in
  `data/attachments/` and the handoff folder. Ask your Claude: *"Delete every item in data/agent.db
  whose payload mentions this email address and tell me how many rows you removed."*

This is a practical summary, not legal advice.

## AI disclosure

The EU AI Act (Article 50) asks that a person is told when they talk to an AI system. This agent
never talks to a guest, so there is no guest-facing line to add. The findings are for your staff.

## Subscription or API: an honest note

**Your Claude Code subscription** (`llm.provider: claude-code` or `interactive`). Flat monthly
cost. A personal Pro or Max subscription is meant for interactive use, and Anthropic's usage policy
and rate limits apply to automated use. This agent asks the model rarely, which suits it. Read the
terms and decide for yourself.

**The Anthropic API** (`llm.provider: anthropic`). Pay per token, clear rules for automated use, proper
rate limits. The right answer if the volume grows. `make report` shows how many model calls ran.

## If something goes wrong

1. Set `mode: shadow` in `config/hotel.yaml`, or `AGENT_MODE=shadow` in `.env`.
2. Remove the schedule (`crontab -e`, `launchctl unload`, or `systemctl disable --now <slug>.timer`).
3. `make doctor` shows the state the agent sees.
4. `data/logs/*.jsonl` has every decision, with the run id, in order.
