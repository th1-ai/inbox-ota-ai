# Front-office notes - what each result means

Copy this file to `knowledge/faq.md` if you want your own notes next to the agent.
These are the five results the agent gives each OTA notice, and what a person does.

**ok** - The notice and the PMS agree. Nobody needs to do anything. The agent files it.

**waiting** - The booking is not in the PMS yet. The channel manager may be slow.
The agent looks again every 30 minutes and tells you only if it stays missing.

**mismatch** - The notice and the PMS disagree (a cancellation still live in the PMS,
different dates, a booking that never arrived). Open the booking in the PMS, fix
it by hand, then approve the item in `make review`. The agent never edits the PMS.

**needs_human** - A guest message, a charge dispute or a payment question. Answer it
in the OTA extranet. The agent never replies through an OTA.

**skipped** - A duplicate notice, a review notice or mail that is not from an OTA.
