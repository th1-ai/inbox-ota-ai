#!/usr/bin/env python3
"""tools/run.py - Inbox OTA AI's main loop: intake -> parse -> match -> compare -> queue.

    python3 tools/run.py --once                  # one pass over new OTA notices
    python3 tools/run.py --once --job recheck    # re-check notices waiting for the PMS
    python3 tools/run.py --watch                 # keep running (main job)
    python3 tools/run.py --once --dry-run        # compute and print, write nothing
    python3 tools/run.py --once --limit 5 --provider mock

One pass: get the emails (the router's handoff files, or the mailbox yourself),
recognise the OTA, parse the notice, match it to the PMS reservation and say
whether they agree. Nothing is ever sent: this agent has no guest draft and no
write to the PMS or an extranet. Findings for a person wait in `make review`.

Exit codes: 0 ok, 3 waiting on an `interactive` answer (see the message),
1 a real error.
"""

from __future__ import annotations

import argparse
import imaplib
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.llm import LLMError, LLMPendingInteractive  # noqa: E402
from core.log import Run, get_logger, summary_line  # noqa: E402
from core.review import WriteBlocked  # noqa: E402
from core.store import Store, StoreError  # noqa: E402

import engine  # noqa: E402
import handoff  # noqa: E402
import intake  # noqa: E402

log = get_logger("run")


def new_stats() -> dict:
    return {"processed": 0, "drafted": 0, "sent": 0, "ok": 0, "mismatch": 0, "needs_human": 0,
            "waiting": 0, "skipped": 0}


def tally(stats: dict, outcome: engine.Outcome) -> None:
    if not outcome.did_work:       # seen before: a finished item, or a notice still waiting
        return
    stats["processed"] += 1
    if outcome.review_status == "pending_review":
        stats["drafted"] += 1          # a proposed PMS note: the only thing this agent drafts
    key = outcome.result if outcome.result in stats else "skipped"
    stats[key] += 1


def print_line(outcome: engine.Outcome) -> None:
    print(f"  {outcome.result:<11} {outcome.summary}")


def main_pass(settings, store, *, limit: int, provider: str | None, now=None) -> tuple[int, dict]:
    stats = new_stats()
    with Run("match", settings, store) as run:
        if settings.dry_run:
            run.stats["dry_run"] = True
        handoff.write_heartbeat(handoff.CODE, settings, now)
        gathered = intake.gather(settings, store, now=now, limit=limit)
        print(f"intake: {gathered.mode}  ({len(gathered.inbound)} email(s) to look at)")
        ctx = engine.Context(settings, store, provider=provider, now=now)
        for inbound in gathered.inbound:
            try:
                outcome = engine.process_notice(ctx, inbound)
            except LLMPendingInteractive as exc:
                run.stats.update(stats)
                print(str(exc))
                return 3, stats
            ho = gathered.handoffs.get(inbound["dedup_key"])
            if ho is not None:
                if outcome.not_ota:
                    handoff.return_to_router(ho, outcome.summary, settings, now)
                else:
                    handoff.finish(ho, engine.handoff_result(outcome), settings, now)
            if outcome.did_work:
                print_line(outcome)
            tally(stats, outcome)
        if not settings.dry_run:
            reaped = store.reap_stuck_sending()
            if reaped:
                log.warn("reaped stuck rows", count=len(reaped))
            handoff.sweep(settings, now)
        run.stats.update(stats)
    return 0, stats


def recheck_pass(settings, store, *, provider: str | None, now=None) -> tuple[int, dict]:
    stats = new_stats()
    with Run("recheck", settings, store) as run:
        if settings.dry_run:
            run.stats["dry_run"] = True
        handoff.write_heartbeat(handoff.CODE, settings, now)
        ctx = engine.Context(settings, store, provider=provider, now=now)
        for outcome, _ in engine.recheck(ctx):
            if outcome.result == "waiting":
                stats["waiting"] += 1
                continue
            stats["processed"] += 1
            stats[outcome.result if outcome.result in stats else "skipped"] += 1
            print_line(outcome)
        run.stats.update(stats)
    return 0, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="run a single pass (default)")
    group.add_argument("--watch", action="store_true", help="keep running on the poll interval")
    parser.add_argument("--job", choices=["main", "recheck"], default="main",
                        help="main = new notices (default); recheck = notices waiting for the PMS")
    parser.add_argument("--dry-run", action="store_true",
                        help="compute and print; write no items, notices, claims or handoff files")
    parser.add_argument("--limit", type=int, default=None, help="max emails per mailbox")
    parser.add_argument("--provider", default=None, help="override llm.provider for this run")
    parser.add_argument("--poll-seconds", type=int, default=None)
    args = parser.parse_args(argv)

    try:
        settings = load_settings(provider=args.provider, dry_run=args.dry_run)
        engine.validate_agent_config(settings)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    store = Store(settings)
    engine.ensure_schema(store)
    limit = args.limit or int(settings.agent_get("limit", 50))
    try:
        def one() -> tuple[int, dict]:
            if args.job == "recheck":
                return recheck_pass(settings, store, provider=args.provider)
            return main_pass(settings, store, limit=limit, provider=args.provider)

        if args.watch:
            wait = args.poll_seconds or int(settings.agent_get("poll_seconds", 300))
            while True:
                code, stats = one()
                print(summary_line(stats, settings.mode))
                if code:
                    return code
                time.sleep(wait)
        code, stats = one()
        print(summary_line(stats, settings.mode))
        print(f"  matched ok {stats['ok']}, mismatch {stats['mismatch']}, needs a person "
              f"{stats['needs_human']}, waiting {stats['waiting']}, skipped {stats['skipped']}")
        return code
    except handoff.HandoffError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except AdapterError as exc:
        print(f"integration error: {exc}", file=sys.stderr)
        print("Run `make doctor` to see what is missing and how to fix it.", file=sys.stderr)
        return 1
    except (imaplib.IMAP4.error, OSError) as exc:
        print(f"mailbox error: {exc}", file=sys.stderr)
        print("Run `make doctor`: it checks the IMAP host, the address and the app password.",
              file=sys.stderr)
        return 1
    except (LLMError, StoreError, WriteBlocked) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
