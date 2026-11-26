#!/usr/bin/env python3
"""tools/demo.py - the whole loop on the bundled sample emails, zero credentials.

    make demo
    python3 tools/demo.py

Forces `llm.provider=mock`, `mode=shadow` and `mock` adapters whatever config/hotel.yaml
says, reads fixtures/inbound/ (12 sample emails for an invented hotel) and matches
the OTA notices against fixtures/hotel/reservations.json. It uses its own database
(data/demo/demo.db) and never touches a shared handoff folder, so it is repeatable
and cannot disturb a real setup.

It runs two passes on a fixed rehearsal clock: the main pass at 08:40 UTC, then the
`recheck` job at 09:30, so you can watch one notice wait for the PMS and then become
a mismatch. Nothing is sent: this agent has no send step at all.

The last line is the pass/fail signal:

    DEMO OK - 12 items processed, 0 drafted, 0 sent (shadow)
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.config import ConfigError, load_settings, sub_data_dir  # noqa: E402
from core.log import summary_line  # noqa: E402
from core.store import Store  # noqa: E402

import engine  # noqa: E402
import run as run_tool  # noqa: E402

PASS_1 = datetime(2026, 6, 2, 8, 40, tzinfo=timezone.utc)
PASS_2 = datetime(2026, 6, 2, 9, 30, tzinfo=timezone.utc)


def main() -> int:
    try:
        settings = load_settings(demo=True)
        demo_dir = sub_data_dir("demo")
        # Standalone on purpose: never read a real router folder from a demo.
        settings.agent.setdefault("intake", {})["mode"] = "imap"
        settings.agent.setdefault("handoff", {})["dir"] = str(demo_dir / "inbox-handoff")
        engine.validate_agent_config(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    demo_db = demo_dir / "demo.db"
    if demo_db.exists():
        demo_db.unlink()          # every `make demo` is a clean, repeatable run
    store = Store(settings, path=demo_db)
    engine.ensure_schema(store)

    print("Inbox OTA AI demo - sample emails from fixtures/inbound/, sample PMS from "
          "fixtures/hotel/\n")
    print("Pass 1 - main job (rehearsal clock 08:40 UTC)")
    code, stats = run_tool.main_pass(settings, store, limit=50, provider="mock", now=PASS_1)
    if code != 0:
        print("demo stopped: the main pass did not finish", file=sys.stderr)
        return 1
    print("\nPass 2 - recheck job (rehearsal clock 09:30 UTC): notices that were waiting for the PMS")
    run_tool.recheck_pass(settings, store, provider="mock", now=PASS_2)

    counts = store.counts()
    print("\nWhere things stand now:")
    print(f"  needs a person : {counts.get('needs_human', 0)}")
    print(f"  filed, no action: {counts.get('skipped', 0)}  (matched, duplicates, mail that is not an OTA notice)")
    print(f"  still waiting  : {counts.get('new', 0)}")
    print("\nNothing was sent or changed: this agent only reads notices. mode is shadow and the "
          "agent has no send step.")
    print("Next: `make run ARGS=\"--provider mock\"` puts the same findings in your own queue and")
    print("`make review` shows them. Then read workflows/10-match.md.\n")
    print(f"DEMO OK — {summary_line(stats, settings.mode)}")
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
