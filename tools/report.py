#!/usr/bin/env python3
"""tools/report.py - what Inbox OTA AI did, and what it cost.

    make report
    python3 tools/report.py [--since 2026-06-01] [--json]

Reads data/agent.db only. Shows: notices by OTA and kind, how each one ended, the
kinds of mismatch, how long matching took, what still waits for a person, and the
model spend. It does not estimate savings: time your own checking for a week before
you switch the agent on and compare (docs/benefits.md).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.config import ConfigError, load_settings  # noqa: E402
from core.store import Store  # noqa: E402

import engine  # noqa: E402
from match_engine import parse_when  # noqa: E402


def collect(store: Store, since: str | None) -> dict:
    where, params = ("WHERE n.created_at >= ?", [since]) if since else ("", [])
    rows = store.db.execute(
        "SELECT n.ota, n.kind, n.received_at, n.parsed_by, m.result, m.match, m.summary, "
        "m.differences_json, m.checked_at, m.recheck_count, i.review_status, i.payload_json "
        f"FROM ota_notices n JOIN ota_matches m ON m.notice_id = n.id "
        f"JOIN items i ON i.id = n.item_id {where}", params).fetchall()
    by_ota = Counter(r["ota"] for r in rows)
    by_kind = Counter(r["kind"] for r in rows)
    by_result = Counter(r["result"] for r in rows)
    mismatch_types: Counter = Counter()
    minutes: list[float] = []
    for r in rows:
        if r["result"] == "mismatch":
            diffs = json.loads(r["differences_json"] or "[]")
            mismatch_types[", ".join(sorted({d["field"] for d in diffs})) or "other"] += 1
        got, seen = parse_when(r["received_at"]), parse_when(r["checked_at"])
        if got and seen and r["result"] != "waiting":
            minutes.append(max(0.0, (seen - got).total_seconds() / 60))
    skipped = store.db.execute("SELECT COUNT(*) AS n FROM items WHERE review_status='skipped' "
                               "AND kind='ota_notice'").fetchone()["n"]
    counts = store.counts()
    sample = store.db.execute("SELECT COUNT(*) AS n FROM items WHERE payload_json LIKE '%\"_sample\": true%'"
                              ).fetchone()["n"]
    return {
        "notices": len(rows), "by_ota": dict(by_ota), "by_kind": dict(by_kind),
        "by_result": dict(by_result), "mismatch_types": dict(mismatch_types),
        "parsed_by_model": sum(1 for r in rows if r["parsed_by"] == "llm"),
        "avg_minutes_to_check": round(sum(minutes) / len(minutes), 1) if minutes else None,
        "waiting_for_pms": by_result.get("waiting", 0),
        "needs_a_person": counts.get("needs_human", 0) + counts.get("pending_review", 0),
        "dealt_with": counts.get("approved", 0) + counts.get("edited", 0) + counts.get("sent", 0),
        "ignored_or_duplicate": skipped - by_result.get("ok", 0) - by_result.get("skipped", 0)
        if skipped >= by_result.get("ok", 0) + by_result.get("skipped", 0) else 0,
        "sample_items": sample, "usage": store.usage_totals(since),
    }


def render(r: dict, mode: str) -> str:
    line = lambda k, v: f"  {k:<28}{v}"  # noqa: E731
    out = ["Inbox OTA AI - report", "-" * 60]
    if r["sample_items"]:
        out.append("  Computed from the shipped sample fixtures, not your property.")
    out += [line("OTA notices matched/checked", r["notices"]),
            line("by OTA", ", ".join(f"{k} {v}" for k, v in r["by_ota"].items()) or "-"),
            line("by kind", ", ".join(f"{k} {v}" for k, v in r["by_kind"].items()) or "-"),
            line("ended as", ", ".join(f"{k} {v}" for k, v in r["by_result"].items()) or "-"),
            line("mismatch kinds", ", ".join(f"{k} {v}" for k, v in r["mismatch_types"].items()) or "-"),
            line("avg minutes to check", r["avg_minutes_to_check"] if r["avg_minutes_to_check"] is not None else "-"),
            line("read by the model", f"{r['parsed_by_model']} notice(s) needed the model fallback"),
            line("waiting for the PMS", r["waiting_for_pms"]),
            line("waiting for a person", r["needs_a_person"]),
            line("dealt with by a person", r["dealt_with"])]
    u = r["usage"]
    out.append(line("model calls", f"{u['calls']} ({u['input_tokens']} in / {u['output_tokens']} out tokens)"))
    out.append(f"  mode: {mode}. This agent sends nothing and edits nothing in the PMS or an extranet.")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", default=None, help="only notices first seen on or after this date")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    store = Store(settings)
    engine.ensure_schema(store)
    try:
        data = collect(store, args.since)
        print(json.dumps(data, indent=2) if args.json else render(data, settings.mode))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
