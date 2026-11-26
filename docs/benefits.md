# Benefits: what to expect and how to measure it

## The case

OTA notices pile up in the reservations inbox and someone checks each against the PMS by hand. The
ones that matter are the few that do not match, and they get lost in the pile.

Inbox OTA AI reads every Booking.com and Expedia notice, matches it to the reservation in your PMS,
and shows your front office only the short list of differences: a cancellation still live in the PMS,
dates that differ, a booking that never arrived, and the guest messages and disputes that need a person.

What it does not do: it does not change a booking in the PMS or an extranet, and it does not answer a guest.
It does not replace your channel manager.

## What to measure

Measure before you switch it on. Count for one normal week:

1. How many OTA notices reached the mailbox.
2. How many minutes someone spent checking them against the PMS.
3. How many mismatches (cancellation still live, wrong dates, missing booking) were found, and how late.

Then compare with `make report` after a month of use:

| Metric | Where |
|---|---|
| Notices checked, by OTA and kind | `make report` |
| How each one ended (ok, waiting, mismatch, needs a person) | `make report` |
| Kinds of mismatch | `make report` |
| Average minutes from arrival to check | `make report` |
| Notices that needed the model | `make report` |
| Findings still waiting for a person | `make report` |

The saving is your own time figure, not a number we promise: the report shows the volume and the speed; you
supply the minutes per manual check from your week of counting.

## Honest caveats

- The agent is as good as the PMS data it reads. A CSV export that is old or lacks the OTA booking number
  gives weak matches. Fix the export first.
- OTA notice formats change. The patterns live in `config/agent.yaml`, so a person can fix one in minutes,
  but someone must watch for a drop in matches after an OTA changes its emails.
- A match only proves the notice and the PMS agree. It does not prove either is right.
- In `shadow` mode the agent changes nothing. The benefit in shadow mode is the list; acting on it is manual.
- A hotel with very few OTA bookings will see little change.
