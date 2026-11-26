#!/usr/bin/env python3
"""tools/review.py - work the review queue: list / show / approve / reject / send / stale.

    python3 tools/review.py list [--status needs_human] [--limit 50]
    python3 tools/review.py show <id>
    python3 tools/review.py approve <id> [--note "fixed in the PMS"]
    python3 tools/review.py reject <id> --reason "false alarm"
    python3 tools/review.py send                # apply approved PMS notes (if enabled)
    python3 tools/review.py stale               # go-live step: clear the shadow-era queue

An <id> can be shortened to its first 6+ characters.

What the buttons mean for this agent. There is no message to a guest, so there is
nothing to edit or send:
  approve  "I looked at it and dealt with it" (you fixed the PMS or answered in the
           extranet). If the item carries a proposed PMS note, approve also OKs the note.
  reject   "False alarm" or "wrong match". The reason is kept.
  send     Writes only the approved PMS notes (ota.add_pms_note: true), through the
           review guard. In shadow mode nothing is written; the approval stays.

Only this tool writes `approved` / `rejected`. Nothing here bypasses `mode: shadow`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.adapters import get_pms  # noqa: E402
from core.adapters.base import AdapterError  # noqa: E402
from core.config import ConfigError, load_settings  # noqa: E402
from core.review import (WriteBlocked, approve, list_queue, reject, show,  # noqa: E402
                         stale_backlog)
from core.store import Store, StoreError, utcnow  # noqa: E402

import handoff  # noqa: E402


def resolve_id(store: Store, text: str) -> str:
    """A full id, or a unique prefix of one."""
    if store.get_item(text) is not None:
        return text
    rows = store.db.execute("SELECT id FROM items WHERE id LIKE ?", (text + "%",)).fetchall()
    if len(text) < 4 or len(rows) != 1:
        raise StoreError(f"no single item starts with '{text}' ({len(rows)} found). "
                         "Run `make review` and copy the id shown.")
    return rows[0]["id"]


def _line(item) -> str:
    summary = (item.payload or {}).get("_summary") or (item.draft or {}).get("summary", "")
    tag = "[SAMPLE] " if item.is_sample else ""
    return f"  {item.id[:8]}  {item.review_status:<14} {tag}{summary[:110]}"


def cmd_list(store, args) -> int:
    items = list_queue(store, status=args.status, limit=args.limit)
    if not items:
        print("Nothing is waiting for you.")
        return 0
    print(f"{len(items)} item(s) waiting:\n")
    for item in items:
        print(_line(item))
    print("\nRun `python3 tools/review.py show <id>` for the detail.")
    return 0


def cmd_show(store, settings, args) -> int:
    item_id = resolve_id(store, args.id)
    detail = show(store, item_id)
    if args.json:
        print(json.dumps(detail, indent=2, ensure_ascii=False, default=str))
        return 0
    item, d = detail["item"], detail["item"].get("draft") or {}
    print(f"item     {item['id']}  ({item['review_status']})")
    print(f"finding  {(item['payload'] or {}).get('_summary') or d.get('summary', '')}")
    if d:
        print(f"notice   {d.get('ota')} {d.get('notice_kind')} {d.get('ota_ref')}   "
              f"match: {d.get('match')}   PMS reservation: {d.get('reservation_id') or 'none'}")
        for diff in d.get("differences") or []:
            print(f"  differs  {diff['field']}: notice {diff['notice']} / PMS {diff['pms']}")
        if d.get("candidates"):
            print(f"  possible PMS bookings: {', '.join(d['candidates'])}")
        for note in d.get("notes") or []:
            print(f"  note     {note}")
        if d.get("pms_note"):
            print(f"  proposed PMS note: {d['pms_note']}")
    payload = item["payload"] or {}
    print(f"email    {payload.get('subject', '')}  from {payload.get('from_email', '')}  "
          f"({payload.get('received_at', '')})")
    print("history")
    for ev in detail["events"]:
        print(f"  {ev['ts']}  {ev['actor']:<6} {ev['action']}")
    return 0


def cmd_approve(store, settings, args) -> int:
    item = approve(store, resolve_id(store, args.id), note=args.note or "")
    handoff.update_done_for_item(item, review_status="approved", note=args.note or "", settings=settings)
    has_note = bool((item.draft or {}).get("pms_note"))
    print(f"approved {item.id[:8]}" + (" - its PMS note waits for `send`" if has_note else
                                         " - recorded as dealt with"))
    return 0


def cmd_reject(store, settings, args) -> int:
    item = reject(store, resolve_id(store, args.id), reason=args.reason or "")
    handoff.update_done_for_item(item, review_status="rejected", note=args.reason or "", settings=settings)
    print(f"rejected {item.id[:8]}")
    return 0


def _claim(store: Store, item_id: str) -> bool:
    """approved -> sending in one conditional UPDATE, so two runners never both write."""
    cur = store.db.execute(
        "UPDATE items SET review_status='sending', updated_at=? WHERE id=? "
        "AND review_status IN ('approved','edited')", (utcnow(), item_id))
    if cur.rowcount == 1:
        store.record_event(item_id, "agent", "status:sending", {"claim": True})
        return True
    return False


def cmd_send(store, settings, args) -> int:
    waiting = [i for i in store.list_items(status=["approved", "edited"], limit=args.limit)
               if (i.draft or {}).get("pms_note")]
    if not waiting:
        print("No approved PMS note is waiting to be written.")
        return 0
    pms = get_pms(settings)
    done = blocked = failed = 0
    for item in waiting:
        if not _claim(store, item.id):
            continue
        item = store.get_item(item.id)
        d = item.draft or {}
        try:
            pms.add_note(d["reservation_id"], d["pms_note"], item=item)
        except WriteBlocked as exc:       # not a failure: the approval stands for go-live
            store.transition(item.id, "approved", "agent", {"blocked": str(exc)[:200]})
            print(f"blocked {item.id[:8]} (approval kept): {exc}")
            blocked += 1
            continue
        except Exception as exc:  # noqa: BLE001 - record and carry on with the batch
            store.mark_send_failed(item.id, str(exc))
            print(f"failed {item.id[:8]}: {exc}")
            failed += 1
            continue
        store.mark_sent(item.id, None)
        handoff.update_done_for_item(store.get_item(item.id), review_status="sent",
                                     note="PMS note written", settings=settings)
        print(f"wrote PMS note on {d['reservation_id']} ({item.id[:8]})")
        done += 1
    print(f"\n{done} written, {blocked} blocked, {failed} failed.")
    return 0 if failed == 0 else 1


def cmd_stale(store, settings, args) -> int:
    moved = stale_backlog(store)
    print(f"marked {len(moved)} item(s) stale. Nothing from before go-live will be written.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list", help="what is waiting for a person")
    p.add_argument("--status", default=None)
    p.add_argument("--limit", type=int, default=50)
    p = sub.add_parser("show", help="the full finding for one item")
    p.add_argument("id")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("approve", help="dealt with (and OK the PMS note, if there is one)")
    p.add_argument("id")
    p.add_argument("--note", default="")
    p = sub.add_parser("reject", help="false alarm or wrong match")
    p.add_argument("id")
    p.add_argument("--reason", "--note", dest="reason", default="")
    p = sub.add_parser("send", help="write the approved PMS notes (ota.add_pms_note)")
    p.add_argument("--limit", type=int, default=20)
    sub.add_parser("stale", help="go-live step: mark everything still waiting as stale")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = Store(settings)
    try:
        if args.command == "list":
            return cmd_list(store, args)
        handlers = {"show": cmd_show, "approve": cmd_approve, "reject": cmd_reject,
                    "send": cmd_send, "stale": cmd_stale}
        return handlers[args.command](store, settings, args)
    except (StoreError, KeyError) as exc:
        print(f"cannot do that: {exc}", file=sys.stderr)
        return 1
    except AdapterError as exc:
        print(f"integration error: {exc}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
