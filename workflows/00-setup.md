# 00 - First-run setup

**Objective.** Take a fresh clone to "the agent reads our OTA notices and matches
them to our PMS, in shadow mode". About 45 minutes, most of it your PMS export and
a mailbox app password.

**You are** the hotel's Claude Code session. Work through the steps in order. Show
each command and its result. Stop and ask when a step needs the hotel's decision.

## 1. Install and see it work (no credentials)

```bash
make setup
make demo
```

`make demo` must end with a line that starts `DEMO OK`. If it does not, read the
error, fix it, and re-run before going on. The demo uses 12 invented emails and an
invented hotel, so nothing here touches the hotel's systems.

## 2. The hotel

Open `config/hotel.yaml` and set the real name, time zone, currency and languages
(`hotel:` block). Ask the hotel for any value you do not know. `make doctor` fails on
the sample name until it is changed.

Keep `mode: shadow`. Do not change it in this workflow.

## 3. The mailbox the OTAs write to

1. Ask which mailbox receives the Booking.com and Expedia notices (usually the
   reservations mailbox) and which provider hosts it.
2. In `config/hotel.yaml` set `systems.email.adapter: imap`.
3. In `config/agent.yaml` set `mailboxes:` (name, address). With one mailbox leave
   `env_prefix: ""`. With several, give each its own prefix, for example `SALES_`.
4. Ask the hotel to create an **app password** for each mailbox (never the login
   password). Put the values in `.env`: `EMAIL_ADDRESS`, `EMAIL_PASSWORD`,
   `IMAP_HOST`, `SMTP_HOST` (and the same names with the prefix for other mailboxes).
   Do not print them back.
5. Run `make doctor`. The line `mailbox <name>` must pass.

The agent reads the mailbox read-only. It never marks a message as read, moves it,
or deletes it.

## 4. The PMS

Start with the universal option, a CSV export:

1. In `config/hotel.yaml` set `systems.pms.adapter: csv`.
2. Ask the hotel to export current and future reservations from the PMS and save
   the file as `data/imports/reservations.csv`. Columns and examples are in
   `docs/integrations.md`. At minimum: `id, external_ref, status, check_in, check_out,
   room_type_name, source, total, currency, guest_last_name`.
3. `external_ref` must hold the OTA booking number. If the PMS stores it in another
   column, tell the hotel to add it to the export: it is what makes matches exact.
4. Plan a refresh. A file older than `ota.max_export_age_hours` (6) holds every
   result as `waiting`. Ask the hotel how the export can run on a schedule.
5. `make doctor` shows `pms export` with the file age.

## 5. The OTA settings

Check `ota.sender_domains` and `ota.sources` in `config/agent.yaml` against a real
notice. Ask the hotel to forward one Booking.com and one Expedia notice of each kind
they get (new, change, cancellation). Read the sender and subject lines. If the real
subject or labels differ from the defaults, change the patterns under `ota.patterns`
(see `workflows/10-match.md`, "Tuning the patterns"). Change config, not code.

## 6. Shared folder (optional)

Only when the hotel also runs the router: `python3 tools/handoff.py init` creates
`../inbox-handoff` next to this repo (or use the path in `handoff.dir`). Without the
router, skip this step: the agent works alone and reads the mailbox itself.

## 7. First real pass

```bash
make run ARGS="--dry-run"
```

A dry run prints what would happen and writes nothing. If `llm.provider` is
`interactive` and a notice needs the model, the run exits with code 3 and parks a
prompt in `data/pending/`: answer it as described in `CLAUDE.md`, then run the same
command again. Then run `make run` for real, and `make review` to see the findings.

## 8. Schedule it

`make schedule ARGS="--all"` prints one snippet per job. Install them (`workflows/99-troubleshooting.md`
lists the usual cron pitfalls). The cadences come from `schedule:` in `config/agent.yaml`.

## Done when

- `make doctor` has no FAIL line.
- One real pass ran and the findings in `make review` look right to the hotel.
- The hotel knows the agent only reads, and that `mode` is `shadow`.

Next: `workflows/10-match.md`, then `workflows/80-review.md`.
