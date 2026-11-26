"""Shared plumbing for the Inbox OTA AI tests (not a test module)."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core.config import AdapterConfig, load_settings  # noqa: E402
from core.store import Store  # noqa: E402

import engine  # noqa: E402

T1 = datetime(2026, 6, 2, 8, 40, tzinfo=timezone.utc)    # main pass of the demo clock
T2 = datetime(2026, 6, 2, 9, 30, tzinfo=timezone.utc)    # recheck pass


def make_settings(tmp_path, *, provider="mock", handoff=True, **agent):
    """Settings from the shipped example config (conftest points AGENT_CONFIG_DIR at it)."""
    settings = load_settings(provider=provider)
    settings.agent.setdefault("handoff", {})["dir"] = str(tmp_path / "inbox-handoff")
    settings.agent.setdefault("intake", {})["mode"] = "imap"
    for key, value in agent.items():
        node = settings.agent
        parts = key.split("__")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return settings


def make_store(settings):
    store = Store(settings)
    engine.ensure_schema(store)
    return store


def inbound_fixture(stem: str) -> dict:
    """An `inbound` dict (the engine's input shape) built from fixtures/inbound/<stem>.json."""
    import handoff
    from intake import fixture_id_for
    m = json.loads((REPO_ROOT / "fixtures" / "inbound" / f"{stem}.json").read_text(encoding="utf-8"))
    return {
        "dedup_key": handoff.dedup_key({"message_id_header": m["message_id"]}, "reservations@example.com"),
        "mailbox": {"name": "reservations", "address": "reservations@example.com"},
        "message_id_header": m["message_id"], "thread_id": m["message_id"], "in_reply_to": "",
        "references": "", "from_email": m["from"], "from_name": m["from_name"], "to": m["to"],
        "cc": [], "subject": m["subject"], "received_at": m["received_at"], "language": "en",
        "body_text": m["body"], "auto_submitted": False, "attachments": [],
        "fixture_id": fixture_id_for(m["message_id"]), "intake": "imap"}


def use_csv_pms(settings, tmp_path, *, age_hours: float | None = None) -> Path:
    """Point the PMS at a copy of fixtures/imports/reservations.csv, optionally aged."""
    import os
    import time
    d = tmp_path / "imports"
    d.mkdir(exist_ok=True)
    target = d / "reservations.csv"
    shutil.copy(REPO_ROOT / "fixtures" / "imports" / "reservations.csv", target)
    if age_hours is not None:
        old = time.time() - age_hours * 3600
        os.utime(target, (old, old))
    settings.systems.pms = AdapterConfig("csv", {"imports_dir": str(d)})
    return target


def init_folder(settings) -> Path:
    import handoff
    return handoff.init_folder(settings)
