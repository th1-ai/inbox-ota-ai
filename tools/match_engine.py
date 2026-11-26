"""tools/match_engine.py - match an OTA notice to a PMS reservation, then compare.

Pure functions over plain dicts and `core.adapters.base.Reservation` objects:
no I/O, no clock (the caller passes `now`), no model. Every decision comes back
with a one-line reason a front-office colleague can check against the email.

Match ladder, first hit wins:
    exact      reservation external_ref (or id) equals the OTA booking number
    strong     source is this OTA, same last name, same check-in and check-out
    candidate  same last name, check-in within `date_tolerance_days` (listed, never trusted)
    missing    nothing found

Results: ok | waiting | mismatch | needs_human | skipped
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from ota_parse import fold

LEVELS = ("exact", "strong", "candidate", "missing")
RESULTS = ("ok", "waiting", "mismatch", "needs_human", "skipped")
KIND_PHRASE = {"new": "new booking", "modified": "change", "canceled": "cancellation",
               "guest_message": "guest message", "dispute": "charge dispute",
               "payment": "payment notice", "review": "review", "other": "notice"}
_CANCELED = re.compile(r"^cancel+ed$", re.I)


@dataclass
class Match:
    level: str = "missing"
    reservation: Any = None
    candidates: list = field(default_factory=list)


@dataclass
class Verdict:
    result: str
    summary: str
    reason: str = ""
    differences: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def parse_when(value: str | None) -> datetime | None:
    """ISO timestamp (with Z or an offset) to an aware UTC datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def short_date(iso: str | None) -> str:
    try:
        d = date.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return str(iso or "?")
    return f"{d.day} {d.strftime('%b')}"


def fmt_age(minutes: float) -> str:
    """'70 min', '5 h', '3 days'."""
    if minutes < 120:
        return f"{minutes:.0f} min"
    if minutes < 2880:
        return f"{minutes / 60:.0f} h"
    return f"{minutes / 1440:.0f} days"


def fmt_money(amount: float | None, currency: str) -> str:
    return f"{currency} {amount:,.2f}" if amount is not None else "?"


def _name_tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[\s,;]+", fold(text)) if t}


def last_name_matches(notice_name: str | None, pms_last_name: str | None) -> bool:
    """Every token of the PMS last name appears in the notice's guest name."""
    want, have = _name_tokens(pms_last_name or ""), _name_tokens(notice_name or "")
    return bool(want) and want <= have


def source_matches(pms_source: str | None, names: list[str]) -> bool:
    text = fold(pms_source or "")
    return bool(text) and any(fold(n) in text for n in names or [])


def _days_apart(a: str | None, b: str | None) -> int | None:
    try:
        return abs((date.fromisoformat(str(a)) - date.fromisoformat(str(b))).days)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# match
# --------------------------------------------------------------------------
def find_match(notice: dict, reservations: list, source_names: list[str],
               tolerance_days: int = 1) -> Match:
    ref = str(notice.get("ota_ref") or "")
    if ref:
        for res in reservations:
            if str(res.external_ref or "") == ref:
                return Match("exact", res)
        for res in reservations:
            if str(res.id or "") == ref:
                return Match("exact", res)
    name, cin, cout = notice.get("guest_name"), notice.get("check_in"), notice.get("check_out")
    for res in reservations:
        if (cin and cout and source_matches(res.source, source_names)
                and last_name_matches(name, res.guest.last_name)
                and res.check_in == cin and res.check_out == cout):
            return Match("strong", res)
    candidates = []
    for res in reservations:
        gap = _days_apart(res.check_in, cin)
        if gap is not None and gap <= tolerance_days and last_name_matches(
                name, res.guest.last_name):
            candidates.append(res)
    return Match("candidate", None, candidates) if candidates else Match("missing")


# --------------------------------------------------------------------------
# compare
# --------------------------------------------------------------------------
def rooms_equal(notice_text: str, pms_name: str, aliases: dict | None = None) -> bool:
    a, b = fold(notice_text), fold(pms_name)
    folded = {fold(k): fold(v) for k, v in (aliases or {}).items()}
    if a in folded:
        a = folded[a]
    return bool(a and b) and (a == b or a in b or b in a)


def _diffs(kind: str, notice: dict, res: Any, aliases: dict | None) -> tuple[list[dict], list[str]]:
    diffs, notes = [], []
    for key, pms_value in (("check_in", res.check_in), ("check_out", res.check_out)):
        if notice.get(key) and notice[key] != pms_value:
            diffs.append({"field": key, "notice": notice[key], "pms": pms_value})
    if kind == "modified":
        text = notice.get("room_type_text")
        if text and res.room_type_name and not rooms_equal(text, res.room_type_name, aliases):
            diffs.append({"field": "room_type", "notice": text, "pms": res.room_type_name})
        total, cur = notice.get("total"), (notice.get("currency") or "")
        if total is not None and res.total:
            if cur and res.currency and cur.upper() != str(res.currency).upper():
                notes.append(f"currencies differ (notice {cur}, PMS {res.currency}): "
                             "total not compared")
            elif abs(float(total) - float(res.total)) >= 0.01:
                diffs.append({"field": "total", "notice": fmt_money(total, cur or res.currency),
                              "pms": fmt_money(res.total, res.currency)})
    return diffs, notes


def _diff_text(diffs: list[dict]) -> str:
    parts = []
    for d in diffs:
        if d["field"] in ("check_in", "check_out"):
            parts.append(f"{d['field'].replace('_', '-')} {short_date(d['notice'])} "
                         f"in the notice, {short_date(d['pms'])} in the PMS")
        else:
            parts.append(f"{d['field'].replace('_', ' ')} {d['notice']} in the notice, "
                         f"{d['pms']} in the PMS")
    return "; ".join(parts)


def compare(kind: str, notice: dict, match: Match, *, label: str, now: datetime,
            received: datetime | None, grace_minutes: int = 45,
            export_age_hours: float | None = None, max_export_age_hours: float = 6,
            stale_escalate_hours: float = 24, room_aliases: dict | None = None) -> Verdict:
    ref = notice.get("ota_ref") or "?"
    head = f"{label} {ref}"
    res = match.reservation
    where = f" (PMS {res.id})" if res is not None else ""

    if kind in ("review", "other"):
        return Verdict("skipped", f"{head} {KIND_PHRASE[kind]}: nothing to check",
                       f"{kind} notices are not matched")
    if kind == "guest_message":
        return Verdict("needs_human", f"{head} guest message{where}: answer it in the extranet",
                       "guest messages are answered by your team, not by this agent")
    if kind in ("dispute", "payment"):
        return Verdict("needs_human", f"{head} {KIND_PHRASE[kind]}{where}: front office",
                       "charge question: front office")

    age_min = ((now - received).total_seconds() / 60) if received else grace_minutes + 1

    if export_age_hours is not None and export_age_hours > max_export_age_hours:
        hours = f"{export_age_hours:.0f} h"
        if received and (now - received) > timedelta(hours=stale_escalate_hours):
            return Verdict("needs_human", f"{head} {KIND_PHRASE[kind]} could not be checked: "
                           f"the PMS export is {hours} old",
                           "PMS export is stale and the notice is older than "
                           f"{stale_escalate_hours:g} h")
        return Verdict("waiting", f"{head} {KIND_PHRASE[kind]} held: PMS export is {hours} old",
                       f"PMS export is {hours} old: refresh data/imports/reservations.csv")

    if kind == "canceled":
        if match.level in ("exact", "strong"):
            if _CANCELED.match(str(res.status or "").strip()):
                return Verdict("ok", f"{head} cancellation matches {res.id} (canceled)")
            return Verdict(
                "mismatch", f"{head} canceled {short_date(received.date().isoformat() if received else '')}"
                            f"; PMS {res.id} still {res.status}",
                "still live in PMS",
                [{"field": "status", "notice": "canceled", "pms": res.status}])
        if match.level == "candidate":
            ids = ", ".join(c.id for c in match.candidates)
            return Verdict("mismatch", f"{head} cancellation has no booking-number match; "
                           f"possible PMS bookings: {ids}", "no confirmed match",
                           [{"field": "match", "notice": ref, "pms": ids}])
        return Verdict("ok", f"{head} cancellation: no reservation in the PMS, nothing to cancel",
                       notes=["no reservation found for this booking number"])

    # new / modified
    if match.level in ("exact", "strong"):
        diffs, notes = _diffs(kind, notice, res, room_aliases)
        if kind == "new" and _CANCELED.match(str(res.status or "").strip()):
            diffs.append({"field": "status", "notice": "new booking", "pms": res.status})
        if diffs:
            what = "PMS not updated" if kind == "modified" else "differs from the PMS"
            return Verdict("mismatch", f"{head} {KIND_PHRASE[kind]} {what} ({res.id}): "
                           f"{_diff_text(diffs)}", what, diffs, notes)
        if not notice.get("check_in"):
            notes.append("notice has no dates: matched on the booking number only")
        return Verdict("ok", f"{head} {KIND_PHRASE[kind]} matches {res.id}"
                       f" ({match.level})", differences=[], notes=notes)

    ids = ", ".join(c.id for c in match.candidates)
    cand = f"; possible PMS bookings: {ids}" if ids else ""
    diffs = [{"field": "match", "notice": ref, "pms": ids or "none"}]
    if age_min < grace_minutes:
        return Verdict("waiting", f"{head} {KIND_PHRASE[kind]} not in the PMS yet: waiting "
                       f"{grace_minutes - age_min:.0f} more min for the channel manager{cand}",
                       "inside the grace window", diffs)
    return Verdict("mismatch", f"{head} {KIND_PHRASE[kind]} not in the PMS after "
                   f"{fmt_age(age_min)}{cand}", "not in PMS", diffs)
