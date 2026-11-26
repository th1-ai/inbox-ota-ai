# 90 - From shadow to live

**Objective.** Decide, with the hotel, whether `mode: live` is worth switching on. For
this agent the difference is small and the risk is low. It never writes to a guest, the
PMS (except an optional note a person approved) or an extranet. In live mode the only
change is that an approved PMS note can be written (`python3 tools/review.py send`).

Going live is the hotel's decision. Never switch it yourself.

## Checklist (all must be true)

- [ ] At least 20 real OTA notices were processed in shadow: `make report`.
- [ ] The front office read the findings for at least one week and agrees they are right.
      A wrong finding rate that costs time is a pattern problem: fix `ota.patterns` first.
- [ ] `make doctor` has no FAIL line: the mailbox answers, the PMS export is fresh
      (or the PMS adapter works), the prompts exist.
- [ ] The PMS export refresh runs on a schedule (CSV adapter), or a live PMS adapter is set.
- [ ] `make schedule ARGS="--all"` was installed and `data/logs/cron.log` shows both jobs running.
- [ ] If `ota.add_pms_note` is on: the front office wants the note, and `data/exports/pms_writes.csv`
      (the "apply by hand" list) was checked once.
- [ ] If the router feeds this agent: `python3 tools/handoff.py status` shows the folder
      ready and the router seen recently.
- [ ] This agent writes nothing to guests, so no signature or AI disclosure line is needed
      here. (`knowledge/disclosure.example.md` is for guest-facing agents.)

## The switch

1. Clear the shadow-era queue so nothing old is written by surprise:

   ```bash
   python3 tools/review.py stale
   ```

2. In `config/hotel.yaml` change `mode: shadow` to `mode: live`. Nothing else.
3. Run `make run ARGS="--dry-run"`, then `make run`. Check `make review`.
4. Say plainly to the hotel what changed: an approved PMS note can now be written. Nothing
   else changed. Guests and OTAs still hear nothing from this agent.

## Kill switch

Set `mode: shadow` again. Writes stop at once and the review queue is kept. To stop reading
mail too, stop the scheduled jobs (`crontab -e`) or set `intake.mode: handoff` with no router.

## After go-live

Check `make report` weekly for a month: mismatches by kind, waiting that never settles, notices
that needed the model. Tune the patterns, not the code.
