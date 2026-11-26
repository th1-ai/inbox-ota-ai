"""tools/handoff.py - the shared `inbox-handoff/1` folder contract.

The same module, with the same public functions, ships in all nine Inbox Engine
repos. An agent works standalone (IMAP + its own gate) or fed by the router
(files in `queue/<code>/`). This file is the only code that touches the folder.

Public functions (identical in every repo):

    dedup_key(msg, mailbox_address)            -> 16 hex chars
    resolve_intake(settings)                   -> "handoff" | "imap"
    write_heartbeat(code)
    claim_email(dedup_key, owner, handoff_id)  -> bool
    claim_next(code)                           -> list[Handoff]
    finish(handoff, result)
    return_to_router(handoff, reason)
    register_thread(message_id, agent, item_id, quote_id)
    write_quote(quote) / read_quotes(status="open") / update_quote(quote_id, **fields)

Every function also takes an optional ``settings=`` (default: load_settings())
and, where time matters, ``now=``. Writes are atomic (tmp/ + os.replace), claims
are exclusive (O_EXCL, or an os.rename), and nothing is written on --dry-run.
A folder that does not exist is never created by an agent (run `init`).

    python3 tools/handoff.py init       # create the folder + CONTRACT
    python3 tools/handoff.py status     # what intake would do, and what is queued
    python3 tools/handoff.py sweep      # delete claims/done files past retention_days
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.log import get_logger  # noqa: E402

CONTRACT = "inbox-handoff/1"
SLUG = "inbox-ota-ai"
CODE = "ota"
VERSION = "0.1.0"
ROUTER = "inbox-router-ai"
log = get_logger("handoff", quiet=True)


class HandoffError(RuntimeError):
    """A readable, one-line problem with the shared folder."""


# --------------------------------------------------------------------------
# the `result` object (spec 12.5). This block is byte-identical in all 9 repos.
# --------------------------------------------------------------------------
RESULT_KEYS = ("outcome", "by", "item_id", "review_status", "summary", "quote_id", "at")
OUTCOMES = ("drafted", "sent", "needs_human", "skipped", "failed")


def normalize_result(result: dict | None, by: str, at: str) -> dict:
    """Every key of spec 12.5 present; `item_id` is the core.store id as a string ("" = none).

    Unknown extra keys are kept. `at` is the time of this result.
    """
    out = {"outcome": "drafted", "by": by, "item_id": "", "review_status": "",
           "summary": "", "quote_id": "", **dict(result or {})}
    out["by"] = str(out.get("by") or by)
    out["item_id"] = "" if out.get("item_id") is None else str(out["item_id"])
    out["review_status"] = str(out.get("review_status") or "")
    out["summary"] = str(out.get("summary") or "")
    out["quote_id"] = str(out.get("quote_id") or "")
    out["at"] = at
    return out


def returned_result(reason: str, by: str, at: str) -> dict:
    """The `result` of a returned file: outcome `skipped`, the reason in `summary`."""
    return normalize_result({"outcome": "skipped", "review_status": "skipped",
                             "summary": reason[:300]}, by, at)


def forced_dir(settings: Any) -> str:
    """`INBOX_HANDOFF_DIR` from the environment wins over `handoff.dir`; ignored in `make demo`."""
    if getattr(settings, "demo", False):
        return ""
    return os.environ.get("INBOX_HANDOFF_DIR", "").strip()


# --------------------------------------------------------------------------
# settings, paths, time
# --------------------------------------------------------------------------
def _settings(settings: Settings | None) -> Settings:
    return settings if settings is not None else load_settings()


def _now(now: datetime | None = None) -> datetime:
    if now is not None:
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    forced = os.environ.get("AGENT_NOW")
    if forced:
        try:
            return datetime.fromisoformat(forced.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _cfg(settings: Settings, key: str, default: Any) -> Any:
    return settings.agent_get(f"handoff.{key}", default)


def handoff_dir_setting(settings: Settings) -> str:
    return str(_cfg(settings, "dir", "../inbox-handoff"))


def root_dir(settings: Settings) -> Path:
    p = Path(forced_dir(settings) or handoff_dir_setting(settings)).expanduser()
    return p if p.is_absolute() else (Path(settings.root) / p).resolve()


def folder_ready(settings: Settings) -> bool:
    """True when the folder exists and its CONTRACT file reads inbox-handoff/1."""
    try:
        return (root_dir(settings) / "CONTRACT").read_text(encoding="utf-8").strip() == CONTRACT
    except OSError:
        return False


def _local_date(settings: Settings, now: datetime) -> str:
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo(settings.hotel.timezone)).strftime("%Y-%m-%d")
    except Exception:  # unknown zone name: fall back to UTC rather than fail
        return now.strftime("%Y-%m-%d")


# --------------------------------------------------------------------------
# atomic file helpers
# --------------------------------------------------------------------------
def _atomic_write(root: Path, target: Path, obj: dict) -> None:
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{target.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# --------------------------------------------------------------------------
# keys (identical in all nine repos)
# --------------------------------------------------------------------------
def _field(msg: Any, name: str) -> str:
    value = msg.get(name, "") if isinstance(msg, dict) else getattr(msg, name, "")
    return str(value or "")


def dedup_key(msg: Any, mailbox_address: str) -> str:
    """16 lowercase hex chars; see section 12.4 of the spec."""
    mid = _field(msg, "message_id_header") or _field(msg, "message_id")
    mid = mid.strip().strip("<>").strip().lower()
    if mid:
        basis = mailbox_address.lower() + "\n" + mid
    else:
        basis = (_field(msg, "from_email").lower() + "\n" + _field(msg, "subject") + "\n"
                 + _field(msg, "received_at") + "\n" + _field(msg, "body_text")[:500])
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def thread_key(message_id: str) -> str:
    return hashlib.sha256(message_id.strip().strip("<>").strip().lower()
                          .encode("utf-8")).hexdigest()[:16]


def make_handoff_id(key: str, hop: int = 1) -> str:
    return f"ho_{key}_{hop}"


def make_quote_id(store: Any, code: str, today: str, *, dry_run: bool = False) -> str:
    """``Q-<CODE>-<YYYYMMDD>-<NNNN>``; the counter never moves on a dry run."""
    n = store.next_sequence("quote", dry_run=dry_run)
    return f"Q-{code.upper()}-{today.replace('-', '')}-{n:04d}"


# --------------------------------------------------------------------------
# intake
# --------------------------------------------------------------------------
def _router_age_minutes(settings: Settings, now: datetime) -> float | None:
    beat = _read_json(root_dir(settings) / "router.heartbeat.json")
    at = _parse((beat or {}).get("at"))
    return None if at is None else (now - at).total_seconds() / 60


def resolve_intake(settings: Settings | None = None, *, now: datetime | None = None) -> str:
    """Pick ``handoff`` or ``imap`` for this pass and log the choice."""
    settings = _settings(settings)
    mode = str(settings.agent_get("intake.mode", "auto")).lower()
    if mode not in ("auto", "handoff", "imap"):
        raise ConfigError(f"intake.mode must be auto, handoff or imap (got '{mode}')")
    if mode == "imap":
        log.info("intake: imap (intake.mode is imap)")
        return "imap"
    if mode == "handoff":
        if not root_dir(settings).is_dir():
            raise HandoffError(f"handoff folder {handoff_dir_setting(settings)} not found: "
                               "run inbox-router-ai setup or set intake.mode: imap")
        log.info("intake: handoff (intake.mode is handoff)")
        return "handoff"
    age = _router_age_minutes(settings, _now(now)) if folder_ready(settings) else None
    limit = float(_cfg(settings, "router_stale_minutes", 15))
    if age is not None and age <= limit:
        log.info(f"intake: handoff (router seen {age:.0f} min ago)")
        return "handoff"
    why = ("no handoff folder" if not folder_ready(settings) else
           "no router heartbeat" if age is None else f"router last seen {age:.0f} min ago")
    log.info(f"intake: imap ({why})")
    return "imap"


def write_heartbeat(code: str = CODE, settings: Settings | None = None,
                    now: datetime | None = None) -> bool:
    """``agents/<code>.heartbeat.json``. Skipped on --dry-run or without the folder."""
    settings = _settings(settings)
    if settings.dry_run or not folder_ready(settings):
        return False
    root = root_dir(settings)
    _atomic_write(root, root / "agents" / f"{code}.heartbeat.json",
                  {"at": _iso(_now(now)), "slug": SLUG, "version": VERSION,
                   "mode": settings.mode})
    return True


# --------------------------------------------------------------------------
# claims (one owner per email)
# --------------------------------------------------------------------------
def claim_email(dedup: str, owner: str, handoff_id: str = "",
                settings: Settings | None = None, now: datetime | None = None) -> bool:
    """Exclusive create of ``claims/<dedup_key>.json``. True when this owner holds it.

    No shared folder means nothing to coordinate: True. On --dry-run nothing is
    created; the answer says whether a real run would get the claim.
    """
    settings = _settings(settings)
    if not folder_ready(settings):
        return True
    path = root_dir(settings) / "claims" / f"{dedup}.json"
    if settings.dry_run:
        existing = _read_json(path) if path.exists() else None
        return not path.exists() or (existing or {}).get("owner") == owner
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"dedup_key": dedup, "owner": owner, "handoff_id": handoff_id,
              "at": _iso(_now(now))}
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        existing = _read_json(path) or {}
        if existing.get("owner") == owner:
            return True
        log.info(f"claimed by {existing.get('owner', 'someone else')}", dedup_key=dedup)
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(record, fh)
        fh.flush()
        os.fsync(fh.fileno())
    return True


def claim_owner(dedup: str, settings: Settings | None = None) -> str:
    """Who holds the claim ("" when nobody does or there is no folder)."""
    settings = _settings(settings)
    data = _read_json(root_dir(settings) / "claims" / f"{dedup}.json") if folder_ready(settings) else None
    return str((data or {}).get("owner", ""))


# --------------------------------------------------------------------------
# the handoff file
# --------------------------------------------------------------------------
@dataclass
class Handoff:
    """One handoff file. ``data`` is the whole JSON object; unknown keys survive."""

    data: dict
    path: Path
    code: str = CODE

    @property
    def handoff_id(self) -> str:
        return str(self.data.get("handoff_id", ""))

    @property
    def dedup_key(self) -> str:
        return str(self.data.get("dedup_key", ""))

    @property
    def hop(self) -> int:
        return int(self.data.get("hop", 1) or 1)

    @property
    def email(self) -> dict:
        return self.data.get("email") or {}

    @property
    def mailbox(self) -> dict:
        return self.data.get("mailbox") or {}

    @property
    def route(self) -> dict:
        return self.data.get("route") or {}


def _stamp(data: dict, status: str, by: str, note: str, now: datetime) -> None:
    data["status"] = status
    data["updated_at"] = _iso(now)
    data.setdefault("history", []).append(
        {"at": _iso(now), "by": by, "status": status, "note": note})


def claim_next(code: str = CODE, settings: Settings | None = None, *,
               limit: int = 100, now: datetime | None = None) -> list[Handoff]:
    """Resume our own claimed files, then claim new ones from ``queue/<code>/``.

    Claim = ``os.rename`` into ``claimed/<code>/``; losing the race is silent. A file
    with another contract, or past ``expires_at``, is left alone. On --dry-run the
    queued files are only read, never renamed.
    """
    settings = _settings(settings)
    root = root_dir(settings)
    if not root.is_dir():
        raise HandoffError(f"handoff folder {handoff_dir_setting(settings)} not found: "
                           "run inbox-router-ai setup or set intake.mode: imap")
    when = _now(now)
    out: list[Handoff] = []
    claimed_dir, queue_dir = root / "claimed" / code, root / "queue" / code
    for path in sorted(claimed_dir.glob("*.json")) if claimed_dir.is_dir() else []:
        data = _read_json(path)
        if data and data.get("contract") == CONTRACT:
            out.append(Handoff(data, path, code))
    if not queue_dir.is_dir():
        return out[:limit]
    for path in sorted(queue_dir.glob("*.json")):
        if len(out) >= limit:
            break
        data = _read_json(path)
        if data is None:
            continue
        if data.get("contract") != CONTRACT:
            log.warn(f"{path.name}: contract {data.get('contract')!r} is not {CONTRACT}; left untouched")
            continue
        expires = _parse(data.get("expires_at"))
        if expires is not None and when > expires:
            log.info(f"{path.name}: expired, left for the router")
            continue
        if settings.dry_run:
            out.append(Handoff(data, path, code))
            continue
        target = claimed_dir / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(path, target)
        except FileNotFoundError:
            continue  # another process took it
        data = _read_json(target) or data
        _stamp(data, "claimed", SLUG, "claimed", when)
        _atomic_write(root, target, data)
        out.append(Handoff(data, target, code))
    return out


def finish(handoff: Handoff, result: dict, settings: Settings | None = None,
           now: datetime | None = None) -> Path | None:
    """Write ``done/<code>/<date>/<id>.json`` and drop the claimed file."""
    settings = _settings(settings)
    if settings.dry_run:
        return None
    when = _now(now)
    root = root_dir(settings)
    data = dict(handoff.data)
    data["result"] = normalize_result({"outcome": "skipped", **result}, SLUG, str(result.get("at") or _iso(when)))
    _stamp(data, "done", SLUG, f"{data['result']['outcome']}: {data['result']['summary']}"[:200], when)
    target = root / "done" / handoff.code / _local_date(settings, when) / f"{handoff.handoff_id}.json"
    _atomic_write(root, target, data)
    _unlink(handoff.path)
    handoff.data, handoff.path = data, target
    return target


def return_to_router(handoff: Handoff, reason: str, settings: Settings | None = None,
                     now: datetime | None = None) -> Path | None:
    """Not mine or cannot do: ``returned/<id>.json``. The router decides what next."""
    settings = _settings(settings)
    if settings.dry_run:
        return None
    when = _now(now)
    data = dict(handoff.data)
    data["result"] = returned_result(reason, SLUG, _iso(when))
    _stamp(data, "returned", SLUG, reason[:200], when)
    target = root_dir(settings) / "returned" / f"{handoff.handoff_id}.json"
    _atomic_write(root_dir(settings), target, data)
    _unlink(handoff.path)
    handoff.data, handoff.path = data, target
    return target


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def update_done_for_item(item: Any, *, review_status: str, note: str = "",
                         settings: Settings | None = None, now: datetime | None = None) -> bool:
    """Rewrite the done file after a later team decision (approve, reject, send, recheck).

    ``item.external_id`` is the dedup_key. Returns False when no done file exists
    (an item that came by IMAP) or there is no folder.
    """
    settings = _settings(settings)
    if settings.dry_run or not folder_ready(settings):
        return False
    root = root_dir(settings)
    found = sorted((root / "done" / CODE).glob(f"*/ho_{item.external_id}_*.json"))
    if not found:
        return False
    path = found[-1]
    data = _read_json(path)
    if data is None:
        return False
    when = _now(now)
    outcome = {"needs_human": "needs_human", "pending_review": "drafted", "approved": "drafted",
               "edited": "drafted", "rejected": "skipped", "stale": "skipped",
               "skipped": "skipped", "sent": "sent", "failed": "failed"}.get(review_status)
    result = dict(data.get("result") or {})
    result.update({"review_status": review_status, "at": _iso(when)})
    if outcome:
        result["outcome"] = outcome
    if note:
        result["summary"] = note
    data["result"] = result
    _stamp(data, "done", "human" if review_status in ("approved", "rejected", "edited") else SLUG,
           f"{review_status}: {note}"[:200], when)
    _atomic_write(root, path, data)
    return True


# --------------------------------------------------------------------------
# threads and quotes
# --------------------------------------------------------------------------
def register_thread(message_id: str, agent: str = CODE, item_id: str = "", quote_id: str = "",
                    settings: Settings | None = None, now: datetime | None = None) -> bool:
    """Record a Message-ID we SENT so the router can send replies back to us."""
    settings = _settings(settings)
    if settings.dry_run or not folder_ready(settings) or not message_id:
        return False
    root = root_dir(settings)
    _atomic_write(root, root / "threads" / f"{thread_key(message_id)}.json",
                  {"message_id": message_id, "agent": agent, "item_id": item_id,
                   "quote_id": quote_id, "at": _iso(_now(now))})
    return True


def known_thread(message_ids: list[str], settings: Settings | None = None) -> dict | None:
    """The ``threads/`` record for the first of these Message-IDs we sent, else None."""
    settings = _settings(settings)
    if not folder_ready(settings):
        return None
    for mid in message_ids:
        if mid and (rec := _read_json(root_dir(settings) / "threads" / f"{thread_key(mid)}.json")):
            return rec
    return None


def _quote_path(settings: Settings, quote_id: str) -> Path:
    if not re.fullmatch(r"Q-[A-Z]{3}-\d{8}-\d{4}", quote_id or ""):
        raise HandoffError(f"bad quote_id {quote_id!r}")
    return root_dir(settings) / "quotes" / f"{quote_id}.json"


def write_quote(quote: dict, settings: Settings | None = None,
                now: datetime | None = None) -> Path | None:
    settings = _settings(settings)
    if settings.dry_run or not folder_ready(settings):
        return None
    record = {"contract": CONTRACT, "status": "open", "shadow": settings.mode != "live",
              "chases": [], "closed_reason": "", **quote, "updated_at": _iso(_now(now))}
    path = _quote_path(settings, record.get("quote_id", ""))
    _atomic_write(root_dir(settings), path, record)
    return path


def read_quotes(status: str | None = "open", settings: Settings | None = None) -> list[dict]:
    settings = _settings(settings)
    folder = root_dir(settings) / "quotes"
    if not folder_ready(settings) or not folder.is_dir():
        return []
    rows = [d for p in sorted(folder.glob("*.json")) if (d := _read_json(p)) is not None]
    return [d for d in rows if status is None or d.get("status") == status]


def update_quote(quote_id: str, settings: Settings | None = None,
                 now: datetime | None = None, **fields: Any) -> dict | None:
    settings = _settings(settings)
    if settings.dry_run or not folder_ready(settings):
        return None
    path = _quote_path(settings, quote_id)
    record = _read_json(path)
    if record is None:
        return None
    record.update(fields)
    record["updated_at"] = _iso(_now(now))
    _atomic_write(root_dir(settings), path, record)
    return record


# --------------------------------------------------------------------------
# housekeeping + CLI
# --------------------------------------------------------------------------
def sweep(settings: Settings | None = None, now: datetime | None = None) -> int:
    """Delete our claims and done files older than ``retention_days``. Returns the count."""
    settings = _settings(settings)
    if settings.dry_run or not folder_ready(settings):
        return 0
    cutoff = time.time() - int(_cfg(settings, "retention_days", 30)) * 86400
    root, removed = root_dir(settings), 0
    for path in list((root / "claims").glob("*.json")) + list((root / "done" / CODE).glob("*/*.json")):
        if path.stat().st_mtime < cutoff:
            _unlink(path)
            removed += 1
    return removed


def init_folder(settings: Settings) -> Path:
    root = root_dir(settings)
    for sub in ("tmp", "claims", "threads", "agents", "quotes", "attachments", "returned", "human",
                f"queue/{CODE}", f"claimed/{CODE}", f"done/{CODE}"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    marker = root / "CONTRACT"
    if not marker.exists():
        marker.write_text(CONTRACT + "\n", encoding="utf-8")
    return root


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["init", "status", "sweep"])
    args = ap.parse_args(argv)
    try:
        settings = load_settings()
        if args.command == "init":
            print(f"handoff folder ready: {init_folder(settings)}")
            return 0
        if args.command == "sweep":
            print(f"removed {sweep(settings)} old file(s)")
            return 0
        root = root_dir(settings)
        print(f"folder:  {handoff_dir_setting(settings)} -> {root}")
        print(f"ready:   {'yes' if folder_ready(settings) else 'no (run: python3 tools/handoff.py init)'}")
        age = _router_age_minutes(settings, _now()) if folder_ready(settings) else None
        print("router:  " + ("not seen" if age is None else f"seen {age:.0f} min ago"))
        for sub in ("queue", "claimed"):
            d = root / sub / CODE
            print(f"{sub}:".ljust(9) + f"{len(list(d.glob('*.json'))) if d.is_dir() else 0} file(s)")
        print(f"intake:  {resolve_intake(settings)}")
        return 0
    except (ConfigError, HandoffError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
