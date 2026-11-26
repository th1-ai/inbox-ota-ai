# knowledge/

Inbox OTA AI decides with rules and config, not with a knowledge base, so this
folder is short.

| File | Used for |
|---|---|
| `property.example.md` | Room names and the channel manager delay. Read only by the model fallbacks (`extract`, `classify_notice`) when a notice is unclear. |
| `faq.example.md` | Notes for your front office: what each result means and what to do. A human document. |
| `disclosure.example.md` | The AI-disclosure line used by guest-facing agents. This agent writes nothing to guests, so it is not used here. |

To use a file, copy it without `.example` (`property.example.md` becomes
`property.md`). The `.example` files are never edited by the agent.

The things a hotel actually tunes live in `config/agent.yaml` under `ota:`:
sender domains, subject and field patterns, the waiting time, room aliases.
