# Property facts - The Marlow House

Copy this file to `knowledge/property.md` and fill in what is true for your hotel.
Inbox OTA AI does not read this file to decide anything: matching is rules and
config. The file is here so a model that is asked to read a confusing notice
(the `extract` and `classify_notice` fallbacks) knows your room names.

## Room types as your PMS spells them

- King Room (60)
- Queen Double (40)
- Junior Suite (20)

If an OTA calls a room something else ("Deluxe King - Non-refundable"), add the
pair under `ota.room_aliases` in `config/agent.yaml` instead of listing it here.

## Channels

- Booking.com and Expedia send their notices to reservations@example.com.
- The channel manager normally delivers a new OTA booking to the PMS within a few
  minutes. `ota.grace_minutes` (45) is how long this agent waits before it calls a
  missing booking a mismatch.

## Who looks at a mismatch

- Front office, during the day shift. Night shift sees the list in the morning.
