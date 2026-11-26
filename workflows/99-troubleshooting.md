# 99 - Troubleshooting

Read the whole error first. Every tool prints one readable line and a hint. Fix the
cause, re-run, then add what you learned to the bottom of this file.

## `make doctor` or a run says

| Message | Cause and fix |
|---|---|
| `handoff folder ../inbox-handoff not found: run inbox-router-ai setup or set intake.mode: imap` | `intake.mode` is `handoff` and the folder is missing. Run the router setup, create it with `python3 tools/handoff.py init`, or set `intake.mode: imap` (or `auto`). |
| `pms_csv: ... reservations.csv not found` | No export. Save the PMS export as `data/imports/reservations.csv` (`docs/integrations.md`). The run stops on purpose: with no file every notice would look like a mismatch. |
| `PMS export is N h old: refresh data/imports/reservations.csv` | The export is older than `ota.max_export_age_hours`. Refresh it. Results are held as `waiting`, not lost. |
| `email_imap: EMAIL_PASSWORD is not set` | Add the app password to `.env`. For a second mailbox the name is `<env_prefix>EMAIL_PASSWORD`, for example `SALES_EMAIL_PASSWORD`. |
| `mailbox error: ... AUTHENTICATIONFAILED` | A normal password was used, or 2-step sign-in blocks IMAP. Create an app password. |
| `config error: ... autonomy must be 'draft'` | Someone set `autonomy: send`. Inbox Engine agents cannot send. Set it back. |
| `waiting for an answer to prompt ...` (exit 3) | Not an error. The `interactive` provider parked a question. Answer it as `CLAUDE.md` describes and run the same command again. |

## Symptoms

**Everything is a mismatch "not in PMS".** The booking number is not in `external_ref`.
Check one booking by hand: does the PMS export carry the OTA number, and in which column?
Add it to the export. The agent also matches `id` and, for `strong`, the source name:
`ota.source_names` must appear in the PMS `source` column ("Booking.com" contains "booking").

**Notices are skipped as "not an OTA domain".** The sender is not in `ota.sender_domains`.
Read the real `From` address of one notice and add its domain (a subdomain also matches).

**The kind is wrong.** Read the subject, then fix the regexes in `ota.patterns.<ota>.subject`.
Order matters: `ota.kind_order` runs dispute first, new last.

**Dates or the booking number are not read.** Fix `ota.patterns.<ota>.fields`. One capture
group per pattern. Month names in English and Spanish are understood; for another language
add the labels and ask for a month-name table change in `tools/ota_parse.py`.

**The same notice arrives twice.** The second one is `skipped` as a duplicate. Different
text (a changed time) is a different notice and is checked on its own.

**Scheduled jobs do nothing.** cron has no environment: use the absolute lines from
`make schedule ARGS="--all"`. On macOS grant cron "Full Disk Access" or use the launchd
snippet. Read `data/logs/cron.log`.

**Two agents answer the same email.** They share one handoff folder. Check
`python3 tools/handoff.py status` and that each agent's `handoff.dir` points to the same
folder; claims in `claims/` stop the second one.

**Start clean.** `make clean` deletes the database, logs and parked prompts. It keeps
`data/imports/`, `config/` and `.env`.

## Learned the hard way

(Add dated notes here.)
