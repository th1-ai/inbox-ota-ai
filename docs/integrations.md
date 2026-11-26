# Connecting your systems

Every connector is one of three things, and the table says which. We do not tell you
an integration exists when it does not.

| Badge | Means |
|---|---|
| **built** | Written against the real API and tested against it. |
| **universal** | Works with any system through a common protocol: IMAP/SMTP, CSV, a folder. |
| **stub** | Interface only. Calling it raises a clear error with a recipe for adding it. |

Check what works on your machine at any time:

```bash
make doctor
```

## What Inbox OTA AI uses

| System | Adapter | Status | Needs | Used for |
|---|---|---|---|---|
| Email | `imap` | **universal** (IMAP read, SMTP not used by this agent) | mailbox address, app password, IMAP host | reading the OTA notices, read-only, one or several mailboxes |
| Email | `mock` | universal | nothing | `make demo`, tests (`fixtures/inbound/`) |
| Email | `gmail` | built | Google OAuth | optional alternative to IMAP; one mailbox |
| PMS | `csv` | **universal** | a reservations export | matching; the recommended start |
| PMS | `mock` | universal | nothing | `make demo`, tests (`fixtures/hotel/`) |
| PMS | `cloudbeds` | built | OAuth app | optional live read; `add_note` through the guard |
| PMS | `cli` | universal | a JSON-speaking CLI | optional bridge to a vendor command line |
| Handoff folder | filesystem | **universal** | a shared folder | the router's files (`tools/handoff.py`) |
| OTA extranets | none | not built | | out of scope: this agent never logs in to Booking.com or Expedia |
| Messaging, Sheets, POS, accounting ... | none | stub / unused | | not used by this agent |

Everything else named in the shared core (WhatsApp, Sheets, payments ...) exists in `core/`
but this agent never calls it. IMAP + SMTP is the universal path for mail and a CSV
export is the universal path for the PMS: they work with any provider and any PMS.

## Email: `imap`

In `config/hotel.yaml`:

```yaml
systems:
  email:
    adapter: imap
```

In `config/agent.yaml` list each mailbox the OTAs write to:

```yaml
mailboxes:
  - name: reservations
    address: reservations@example.com
    env_prefix: ""          # plain variables below
  - name: sales
    address: sales@example.com
    env_prefix: "SALES_"    # SALES_EMAIL_PASSWORD, SALES_IMAP_HOST ...
```

In `.env` (use an app password, never the login password):

```
EMAIL_ADDRESS=reservations@example.com
EMAIL_PASSWORD=
IMAP_HOST=imap.example.com
IMAP_PORT=993
SALES_EMAIL_ADDRESS=sales@example.com
SALES_EMAIL_PASSWORD=
SALES_IMAP_HOST=imap.example.com
```

A prefixed mailbox never falls back to the plain variables. The agent opens mail
read-only (`BODY.PEEK`): it never marks a message read, moves it or deletes it.
Test with `make doctor` (one `mailbox <name>` line each). Attachments are saved to
`data/attachments/<key>/` with a checksum, at most 15 MB each, and never opened.

## PMS: `csv`

Export your reservations and save the file as `data/imports/reservations.csv`:

| Column | Meaning |
|---|---|
| `id` | the PMS reservation id |
| `external_ref` | the OTA booking number (the key to an exact match) |
| `status` | `confirmed`, `cancelled` ... (a cancelled booking matches `^cancel+ed$`) |
| `check_in`, `check_out` | `YYYY-MM-DD` |
| `room_type_name` | the room type as the PMS names it |
| `source` | the channel, for example `Booking.com` or `Expedia` |
| `total`, `currency` | the stay total |
| `guest_last_name` | for the name match |

Header names are matched loosely (`checkIn`, `Check In` and `check_in` all work) and extra
columns are kept. `fixtures/imports/reservations.csv` is a complete example. Refresh the
file at least every `ota.max_export_age_hours` (6): an older file holds every check as
`waiting`, and the run says so. A missing file stops the run on purpose.

The CSV adapter cannot write to your PMS. With `ota.add_pms_note: true` an approved note is
appended to `data/exports/pms_writes.csv` for a person to apply by hand.

**Refresh on a schedule.** Most PMSs can email or save a scheduled report. Point that report
at `data/imports/reservations.csv`, or ask your Claude to write a small export tool for your
PMS (`## Implement your own` below).

## PMS: `cloudbeds` (built, optional)

Reads reservations live, so the file-age check does not apply. Needs `CLOUDBEDS_CLIENT_ID`,
`CLOUDBEDS_CLIENT_SECRET`, `CLOUDBEDS_REFRESH_TOKEN`, `CLOUDBEDS_PROPERTY_ID` in `.env`. Set
`systems.pms.adapter: cloudbeds` and run `make doctor`. Keep the PMS note off until a person
has watched the matches for a week.

## Handoff folder (the router)

Set `handoff.dir` in `config/agent.yaml` to the folder the router and the other Inbox Engine
agents share (default `../inbox-handoff`). `python3 tools/handoff.py init` creates it,
`python3 tools/handoff.py status` shows what is queued. Test: `make doctor` line `handoff folder`.
Without the router leave `intake.mode: auto` and the agent reads the mailbox itself.

## Implement your own

<a id="implement-your-own"></a>

The interface is small on purpose, and your Claude Code session can do this with
you in an afternoon. Open `claude` in this folder and paste:

> Read `docs/integrations.md#implement-your-own` and `core/adapters/base.py`.
> I need a PMS adapter for **<your system>**. Its API docs are at **<url>** and
> I have credentials in `.env` as `<VAR names>`. Copy `core/adapters/pms_csv.py`
> as the shape, implement `ping`, `capabilities` and the read methods first,
> register it in `core/adapters/__init__.py`, and stop before the write methods
> so I can check the reads with `make doctor`.

### The five steps

**1. Copy the closest existing adapter.**
`core/adapters/pms_csv.py` for a PMS, `email_imap.py` for a mailbox,
`messaging_webhook.py` for a chat channel. They are short and heavily commented.

**2. Implement `ping()` and `capabilities()` first.**

```python
def ping(self) -> HealthCheck:
    """Never raises. Returns ok=False with a fix_hint a hotel can act on."""

def capabilities(self) -> set[str]:
    """The method names that actually do something on this adapter."""
```

`make doctor` reads both. Getting them right first means the rest of the work has
a feedback loop.

**3. Implement the reads.** Map the vendor's fields onto the dataclasses in
`core/adapters/base.py` (`Reservation`, `Guest`, `RoomType`, `RateRow`,
`EmailMessage`, `ChatMessage`). Put anything you do not map into `.extra` rather
than dropping it. Dates are ISO `YYYY-MM-DD`. Money is a float in the hotel's
currency.

**4. Implement the writes, each with the guard.**

```python
from core.adapters.base import guarded_write

@guarded_write("pms_write")
def add_note(self, reservation_id: str, text: str) -> dict:
    ...
```

The decorator is not optional. Without it your adapter can write while the agent
is in shadow mode, which defeats the entire safety model. The action name should
be one of the values in `review.require_approval_for`.

**5. Register it.** One line in `core/adapters/__init__.py`:

```python
REGISTRY["pms"]["yoursystem"] = "core.adapters.pms_yoursystem:YourSystemPMS"
```

Then set `systems.pms.adapter: yoursystem` in `config/hotel.yaml` and run
`make doctor`.

### Rules that matter

- **`ping()` never raises.** It returns `HealthCheck(ok=False, ...)` with a hint.
  A broken adapter must still produce a readable doctor table.
- **Every write is decorated.** No exceptions.
- **Rate limits belong in the adapter.** Use `core/adapters/_http.py:RateLimiter`.
  Retry 429 and 5xx with backoff; never retry a 4xx.
- **Never log a credential.** `core/log.py` masks anything whose key looks like a
  secret, but do not rely on it.
- **Redact on ingestion.** Any guest-written text goes through
  `core.redact.redact()` before it is stored or shown to a model.
- **Write a test.** Copy `tests/test_core_adapters_mock_csv.py`. It should run
  with no network: feed your parser a fixture, check the dataclass that comes out.

### `core/` is shared

`core/` is identical in all 28 agents in this family. If you change something in
`core/`, keep it generic - a hotel-specific tweak belongs in `tools/` or in your
own adapter file, not in the shared runtime.
