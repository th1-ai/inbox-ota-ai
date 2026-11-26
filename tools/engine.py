"""tools/engine.py - Inbox OTA AI's loop for one email: parse, dedup, match, compare, queue.

Deterministic decisioning, a model only for language: regexes read the notice,
the match ladder and the compare rules decide (tools/match_engine.py), and a
model is asked only when the regexes cannot tell the kind (`classify_notice`)
or cannot find a required field (`extract`). There is no guest draft and no
model-written text anywhere in this agent.

Stages are resumable: the kind and the extracted fields are cached on the item
(`_kind`, `_extract`) the moment they resolve, so an `interactive` pause on a
later stage never repeats an earlier one. Idempotency markers (the
`ota_notices` row) are written only after every stage that can pause.

`--dry-run` computes and prints; it writes no item, notice, match or event.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.adapters import get_pms
from core.adapters.base import AdapterNotConfigured
from core.config import ConfigError, Settings
from core.llm import LLMSchemaError, complete
from core.log import get_logger
from core.store import Item, Store
from core.templates import build_prompt

import handoff
from match_engine import Match, Verdict, compare, find_match, parse_when
from ota_parse import (body_hash, classify_by_pattern, identify_ota, merge_llm_fields,
                       missing_required, parse_fields)

log = get_logger("engine", quiet=True)   # run.py prints the one line per email
SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "prompts" / "schemas"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ota_notices (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id        TEXT NOT NULL UNIQUE,
  ota            TEXT NOT NULL,
  kind           TEXT NOT NULL,
  ota_ref        TEXT NOT NULL,
  guest_name     TEXT,
  check_in       TEXT,
  check_out      TEXT,
  room_type_text TEXT,
  total          REAL,
  currency       TEXT,
  parsed_by      TEXT NOT NULL,
  body_hash      TEXT NOT NULL,
  received_at    TEXT,
  created_at     TEXT NOT NULL,
  UNIQUE (ota, ota_ref, kind, body_hash)
);
CREATE TABLE IF NOT EXISTS ota_matches (
  notice_id        INTEGER PRIMARY KEY REFERENCES ota_notices(id),
  reservation_id   TEXT,
  match            TEXT NOT NULL,
  result           TEXT NOT NULL,
  differences_json TEXT,
  summary          TEXT,
  checked_at       TEXT NOT NULL,
  recheck_count    INTEGER NOT NULL DEFAULT 0
);
"""


def ensure_schema(store: Store) -> None:
    store.migrate(SCHEMA_SQL)


def _schema(name: str) -> dict:
    return json.loads((SCHEMAS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def validate_agent_config(settings: Settings) -> None:
    """One readable line per problem. Called by run, demo and doctor."""
    if str(settings.agent_get("autonomy", "draft")).lower() != "draft":
        raise ConfigError("config/agent.yaml autonomy must be 'draft': Inbox Engine agents "
                          "never send on their own (docs/safety.md).")
    if str(settings.agent_get("intake.mode", "auto")).lower() not in ("auto", "handoff", "imap"):
        raise ConfigError("config/agent.yaml intake.mode must be auto, handoff or imap.")
    if not settings.agent_get("ota.sender_domains"):
        raise ConfigError("config/agent.yaml ota.sender_domains is empty: nothing would be "
                          "accepted. Copy it from config/agent.example.yaml.")
    for ota, domains in (settings.agent_get("ota.sources", {}) or {}).items():
        if not domains:
            raise ConfigError(f"config/agent.yaml ota.sources.{ota} has no domains.")


# --------------------------------------------------------------------------
# context shared by one pass
# --------------------------------------------------------------------------
class Context:
    """Settings, store, clock and the PMS reservations, loaded once per pass."""

    def __init__(self, settings: Settings, store: Store, *, provider: str | None = None,
                 now: datetime | None = None) -> None:
        self.settings, self.store, self.provider = settings, store, provider
        self.now = handoff._now(now)
        self._pms: Any = None
        self._reservations: list | None = None
        self._dry_seen: set[tuple] = set()      # --dry-run cannot write the ledger, so remember here

    @property
    def dry(self) -> bool:
        return self.settings.dry_run

    @property
    def pms(self) -> Any:
        if self._pms is None:
            self._pms = get_pms(self.settings)
        return self._pms

    def _csv_file(self) -> Path | None:
        if self.settings.systems.pms.adapter != "csv":
            return None
        return Path(self.pms.dir) / "reservations.csv"

    def export_age_hours(self) -> float | None:
        """Age of the CSV export; None for every adapter that reads live data."""
        path = self._csv_file()
        if path is None or not path.exists():
            return None
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        return max(0.0, (self.now - mtime).total_seconds() / 3600)

    def reservations(self) -> list:
        if self._reservations is None:
            path = self._csv_file()
            if path is not None and not path.exists():
                raise AdapterNotConfigured(
                    f"pms_csv: {path} not found. Export your reservations from the PMS and save "
                    "the file there (docs/integrations.md), or use the mock adapter to try it.")
            back = int(self.settings.agent_get("ota.pms_lookback_days", 365))
            ahead = int(self.settings.agent_get("ota.pms_lookahead_days", 730))
            start = (self.now - timedelta(days=back)).date().isoformat()
            end = (self.now + timedelta(days=ahead)).date().isoformat()
            self._reservations = list(self.pms.list_reservations(start, end))
        return self._reservations

    def label(self, ota: str) -> str:
        return str(self.settings.agent_get(f"ota.labels.{ota}", ota))


@dataclass
class Outcome:
    status: str                  # processed | waiting | skipped | already
    result: str                  # ok | waiting | mismatch | needs_human | skipped
    summary: str
    review_status: str
    item: Item | None = None
    did_work: bool = True
    not_ota: bool = False        # handoff mode: the file goes back to the router
    extra: dict = field(default_factory=dict)

    @property
    def handoff_outcome(self) -> str:
        if self.review_status == "needs_human":
            return "needs_human"
        if self.review_status in ("pending_review", "approved", "edited"):
            return "drafted"
        return "skipped"


def handoff_result(outcome: Outcome) -> dict:
    prefix = "waiting: " if outcome.result == "waiting" else ""
    return {"outcome": outcome.handoff_outcome,
            "item_id": outcome.item.id if outcome.item else "",
            "review_status": outcome.review_status,
            "summary": (prefix + outcome.summary)[:300]}


def _from_item(item: Item) -> Outcome:
    payload = item.payload or {}
    return Outcome("already", str(payload.get("_result") or "skipped"),
                   str(payload.get("_summary") or ""), item.review_status, item, did_work=False)


# --------------------------------------------------------------------------
# small store helpers
# --------------------------------------------------------------------------
def _cache(ctx: Context, item: Item | None, key: str, value: Any) -> Item | None:
    if item is None or ctx.dry:
        return item
    return ctx.store.set_fields(item.id, payload={**(item.payload or {}), key: value}) or item


def _notice_for_item(store: Store, item_id: str) -> sqlite3.Row | None:
    return store.db.execute("SELECT * FROM ota_notices WHERE item_id=?", (item_id,)).fetchone()


def _settle(ctx: Context, item: Item | None, to: str, summary: str, result: str,
            detail: dict | None = None) -> Item | None:
    """Record the human-readable result on the item and move it out of ``new``."""
    if item is None or ctx.dry:
        return item
    item = ctx.store.set_fields(
        item.id, payload={**(item.payload or {}), "_summary": summary, "_result": result}) or item
    item = ctx.store.transition(item.id, to, "agent", {"summary": summary, **(detail or {})})
    log.info(summary, item_id=item.id, status=to, result=result)
    return item


def _to_human(ctx: Context, item: Item | None, summary: str, reason: str) -> Outcome:
    if item is not None and not ctx.dry:
        ctx.store.set_fields(item.id, error=reason[:300],
                             draft={"kind": "mismatch_report", "result": "needs_human",
                                    "summary": summary, "reason": reason, "differences": []})
    item = _settle(ctx, item, "needs_human", summary, "needs_human", {"reason": reason})
    return Outcome("processed", "needs_human", summary, "needs_human", item)


def _llm(ctx: Context, item: Item | None, task: str, kind_hint: str, inbound: dict) -> dict:
    prompt_item = {"kind": kind_hint, "from": inbound["from_email"],
                   "subject": inbound["subject"], "received_at": inbound["received_at"],
                   "body": inbound["body_text"][:4000]}
    prompt = build_prompt(task, settings=ctx.settings, item=prompt_item,
                          fixture_id=inbound.get("fixture_id") or None)
    result = complete(task, prompt, _schema(task), settings=ctx.settings, provider=ctx.provider,
                      store=None if ctx.dry else ctx.store, item_id=item.id if item else None,
                      fixture_id=inbound.get("fixture_id") or None)
    return result.data or {}


# --------------------------------------------------------------------------
# the one-email pipeline
# --------------------------------------------------------------------------
def process_notice(ctx: Context, inbound: dict) -> Outcome:
    """Handle one inbound email end to end. Safe to call again for the same email."""
    s, store = ctx.settings, ctx.store
    key = inbound["dedup_key"]
    existing = store.get_by_external("email", key)
    if existing is not None and existing.review_status != "new":
        return _from_item(existing)
    if existing is not None and _notice_for_item(store, existing.id) is not None:
        return Outcome("waiting", "waiting", str((existing.payload or {}).get("_summary", "")),
                       "new", existing, did_work=False)

    payload = {k: v for k, v in inbound.items() if not k.startswith("_")}
    sources = s.agent_get("ota.sources", {}) or {}
    ota = identify_ota(inbound["from_email"], sources)
    reject = inbound.get("_reject") or (None if ota else
                                        f"sender {inbound['from_email'].rpartition('@')[2]} is not a known OTA")
    if reject:
        reject = f"ignored: {reject}: \"{inbound['subject'][:50]}\" from {inbound['from_email']}"
        item = None if ctx.dry else store.upsert_item("email", key, kind="ota_notice", payload=payload)
        item = _settle(ctx, item, "skipped", reject, "skipped")
        return Outcome("skipped", "skipped", reject, "skipped", item,
                       not_ota=inbound.get("intake") == "handoff")

    item = None if ctx.dry else store.upsert_item("email", key, kind="ota_notice", payload=payload)
    cached = dict((item.payload if item else existing.payload if existing else {}) or {})
    label = ctx.label(ota)
    patterns = s.agent_get("ota.patterns", {}) or {}
    order = list(s.agent_get("ota.kind_order", []) or [])

    try:
        # stage 1: what kind of notice is it?
        kind_info = cached.get("_kind")
        if not kind_info:
            kind = classify_by_pattern(ota, inbound["subject"], inbound["body_text"], patterns, order)
            if kind:
                kind_info = {"kind": kind, "confidence": 1.0, "by": "regex"}
            else:
                data = _llm(ctx, item, "classify_notice", "", inbound)
                kind_info = {"kind": data.get("kind", "other"),
                             "confidence": float(data.get("confidence", 0.0)), "by": "llm"}
            item = _cache(ctx, item, "_kind", kind_info)
        kind = kind_info["kind"]
        min_conf = float(s.agent_get("ota.llm_min_confidence", 0.6))
        if kind_info["by"] == "llm" and kind_info["confidence"] < min_conf:
            return _to_human(ctx, item, f"{label} notice \"{inbound['subject'][:60]}\": could "
                             "not tell what kind of notice this is", "kind unclear")

        # stage 2: the booking facts (regex first, a model only for the gaps)
        fields = parse_fields(ota, inbound["subject"], inbound["body_text"], patterns)
        parsed_by = "regex"
        if missing_required(kind, fields):
            llm_fields = cached.get("_extract")
            if llm_fields is None:
                llm_fields = _llm(ctx, item, "extract", kind, inbound)
                item = _cache(ctx, item, "_extract", llm_fields)
            fields = merge_llm_fields(fields, llm_fields)
            parsed_by = "llm"
        if not fields.get("ota_ref"):
            return _to_human(ctx, item, f"{label} notice \"{inbound['subject'][:60]}\" has no "
                             "booking number: open it in the extranet", "no booking number")
    except LLMSchemaError as exc:
        return _to_human(ctx, item, f"{label} notice \"{inbound['subject'][:60]}\": the model's "
                         "answer could not be used", f"schema error: {exc}"[:250])

    notice = {**fields, "kind": kind, "ota": ota, "parsed_by": parsed_by,
              "body_hash": body_hash(inbound["body_text"]), "received_at": inbound["received_at"]}

    # stage 3: dedup (an idempotency marker, so only now that nothing can pause any more)
    twin = store.db.execute(
        "SELECT item_id, received_at FROM ota_notices WHERE ota=? AND ota_ref=? AND kind=? AND body_hash=?",
        (ota, notice["ota_ref"], kind, notice["body_hash"])).fetchone()
    ledger_key = (ota, notice["ota_ref"], kind, notice["body_hash"])
    if twin is None and ctx.dry and ledger_key in ctx._dry_seen:
        twin = {"item_id": "earlier in this pass", "received_at": "earlier in this pass"}
    if ctx.dry:
        ctx._dry_seen.add(ledger_key)
    if twin is not None and (item is None or twin["item_id"] != item.id):
        summary = (f"{label} {notice['ota_ref']} duplicate notice (already filed from the "
                   f"email received {twin['received_at']})")
        if item is not None and not ctx.dry:
            store.set_fields(item.id, intent=kind, confidence=kind_info["confidence"])
        item = _settle(ctx, item, "skipped", summary, "skipped", {"duplicate_of": twin["item_id"]})
        return Outcome("skipped", "skipped", summary, "skipped", item)

    notice_id = None
    if item is not None and not ctx.dry:
        notice_id = _insert_notice(store, item.id, notice, ctx.now)

    # stage 4: match + compare, then queue
    return _decide(ctx, item, notice_id, notice, kind_info, label)


def _insert_notice(store: Store, item_id: str, n: dict, now: datetime) -> int:
    cur = store.db.execute(
        "INSERT INTO ota_notices (item_id, ota, kind, ota_ref, guest_name, check_in, check_out,"
        " room_type_text, total, currency, parsed_by, body_hash, received_at, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (item_id, n["ota"], n["kind"], n["ota_ref"], n.get("guest_name"), n.get("check_in"),
         n.get("check_out"), n.get("room_type_text"), n.get("total"), n.get("currency"),
         n["parsed_by"], n["body_hash"], n.get("received_at"), now.isoformat(timespec="seconds")))
    return int(cur.lastrowid)


def _verdict_for(ctx: Context, notice: dict, label: str) -> tuple[Match, Verdict]:
    s = ctx.settings
    ota = notice["ota"]
    match = find_match(notice, ctx.reservations(), list(s.agent_get(f"ota.source_names.{ota}", [])),
                       int(s.agent_get("ota.date_tolerance_days", 1)))
    verdict = compare(
        notice["kind"], notice, match, label=label, now=ctx.now,
        received=parse_when(notice.get("received_at")),
        grace_minutes=int(s.agent_get("ota.grace_minutes", 45)),
        export_age_hours=ctx.export_age_hours(),
        max_export_age_hours=float(s.agent_get("ota.max_export_age_hours", 6)),
        stale_escalate_hours=float(s.agent_get("ota.stale_escalate_hours", 24)),
        room_aliases=dict(s.agent_get("ota.room_aliases", {}) or {}))
    return match, verdict


def _finding(notice: dict, match: Match, verdict: Verdict, pms_note: str | None) -> dict:
    """What a person sees in `make review`. Never a message to a guest."""
    res = match.reservation
    return {"kind": "mismatch_report" if verdict.result in ("mismatch", "needs_human") else "match_report",
            "ota": notice["ota"], "notice_kind": notice["kind"], "ota_ref": notice["ota_ref"],
            "result": verdict.result, "summary": verdict.summary, "reason": verdict.reason,
            "match": match.level, "reservation_id": res.id if res is not None else "",
            "candidates": [c.id for c in match.candidates], "differences": verdict.differences,
            "notes": verdict.notes, "pms_note": pms_note}


def _decide(ctx: Context, item: Item | None, notice_id: int | None, notice: dict,
            kind_info: dict, label: str) -> Outcome:
    s = ctx.settings
    match, verdict = _verdict_for(ctx, notice, label)
    pms_note = None
    if (verdict.result == "ok" and s.agent_get("ota.add_pms_note", False)
            and match.reservation is not None):
        pms_note = (f"[OTA {notice['ota']} {notice['kind']} {notice['ota_ref']} "
                    f"matched {ctx.now.date().isoformat()}]")
    finding = _finding(notice, match, verdict, pms_note)

    if item is not None and not ctx.dry:
        ctx.store.set_fields(item.id, intent=notice["kind"], confidence=kind_info["confidence"],
                             draft=finding)
        ctx.store.db.execute(
            "INSERT INTO ota_matches (notice_id, reservation_id, match, result, differences_json,"
            " summary, checked_at, recheck_count) VALUES (?,?,?,?,?,?,?,0)",
            (notice_id, finding["reservation_id"], match.level, verdict.result,
             json.dumps(verdict.differences), verdict.summary, ctx.now.isoformat(timespec="seconds")))
        ctx.store.record_event(item.id, "agent", "ota_match", {
            "match": match.level, "result": verdict.result, "summary": verdict.summary,
            "reason": verdict.reason, "differences": verdict.differences, "notes": verdict.notes})

    if verdict.result == "waiting":
        if item is not None and not ctx.dry:
            item = ctx.store.set_fields(item.id, payload={
                **(item.payload or {}), "_summary": verdict.summary, "_result": "waiting"}) or item
            log.info(verdict.summary, item_id=item.id, result="waiting")
        return Outcome("waiting", "waiting", verdict.summary, "new", item)
    return _finalize(ctx, item, verdict, pms_note)


def _status_for(verdict: Verdict, pms_note: str | None) -> str:
    if verdict.result in ("mismatch", "needs_human"):
        return "needs_human"
    if verdict.result == "ok" and pms_note:
        return "pending_review"
    return "skipped"


def _finalize(ctx: Context, item: Item | None, verdict: Verdict, pms_note: str | None) -> Outcome:
    to = _status_for(verdict, pms_note)
    item = _settle(ctx, item, to, verdict.summary, verdict.result, {"reason": verdict.reason})
    return Outcome("processed", verdict.result, verdict.summary, to, item)


# --------------------------------------------------------------------------
# the recheck job: notices that were waiting for the PMS
# --------------------------------------------------------------------------
def recheck(ctx: Context) -> list[tuple[Outcome, str]]:
    """Re-compare every ``waiting`` notice. Returns ``(outcome, previous_result)`` pairs."""
    store = ctx.store
    rows = store.db.execute(
        "SELECT n.*, m.recheck_count AS recheck_count FROM ota_matches m "
        "JOIN ota_notices n ON n.id = m.notice_id WHERE m.result = 'waiting' ORDER BY n.id").fetchall()
    out: list[tuple[Outcome, str]] = []
    for row in rows:
        notice = dict(row)
        item = store.get_item(notice["item_id"])
        if item is None:
            continue
        label = ctx.label(notice["ota"])
        match, verdict = _verdict_for(ctx, notice, label)
        pms_note = None
        if (verdict.result == "ok" and ctx.settings.agent_get("ota.add_pms_note", False)
                and match.reservation is not None):
            pms_note = (f"[OTA {notice['ota']} {notice['kind']} {notice['ota_ref']} "
                        f"matched {ctx.now.date().isoformat()}]")
        if ctx.dry:
            out.append((Outcome("processed" if verdict.result != "waiting" else "waiting",
                                verdict.result, verdict.summary, _status_for(verdict, pms_note), item), "waiting"))
            continue
        store.db.execute(
            "UPDATE ota_matches SET reservation_id=?, match=?, result=?, differences_json=?,"
            " summary=?, checked_at=?, recheck_count=recheck_count+1 WHERE notice_id=?",
            (match.reservation.id if match.reservation is not None else "", match.level,
             verdict.result, json.dumps(verdict.differences), verdict.summary,
             ctx.now.isoformat(timespec="seconds"), notice["id"]))
        if verdict.result == "waiting":
            out.append((Outcome("waiting", "waiting", verdict.summary, "new", item, did_work=False),
                        "waiting"))
            continue
        store.set_fields(item.id, draft=_finding(notice, match, verdict, pms_note))
        outcome = _finalize(ctx, item, verdict, pms_note)
        store.record_event(item.id, "agent", "ota_recheck", {
            "result": verdict.result, "summary": verdict.summary})
        handoff.update_done_for_item(item, review_status=outcome.review_status,
                                     note=verdict.summary, settings=ctx.settings, now=ctx.now)
        out.append((outcome, "waiting"))
    return out
