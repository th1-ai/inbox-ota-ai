"""The review queue, the PMS-note path, config validation and readable errors."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from ota_helpers import REPO_ROOT, T1, make_settings, make_store  # noqa: F401
from core.config import ConfigError, sub_data_dir
import engine
import handoff as H
import review as review_tool
import run as run_tool


def edit_agent_yaml(**dotted):
    path = Path(os.environ["AGENT_CONFIG_DIR"]) / "agent.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for key, value in dotted.items():
        node = data
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def seeded(tmp_path, **cfg):
    edit_agent_yaml(**{"intake.mode": "imap", "handoff.dir": str(tmp_path / "inbox-handoff"), **cfg})
    from core.config import load_settings
    settings = load_settings(provider="mock")
    store = make_store(settings)
    run_tool.main_pass(settings, store, limit=50, provider="mock", now=T1)
    return settings, store


def test_autonomy_other_than_draft_is_refused_with_one_readable_line(tmp_path):
    settings = make_settings(tmp_path)
    settings.agent["autonomy"] = "send"
    with pytest.raises(ConfigError) as exc:
        engine.validate_agent_config(settings)
    assert "autonomy must be 'draft'" in str(exc.value) and "\n" not in str(exc.value)


def test_run_prints_a_hint_not_a_traceback_for_bad_config_and_missing_folder(tmp_path, capsys):
    edit_agent_yaml(**{"autonomy": "send"})
    assert run_tool.main(["--once", "--provider", "mock"]) == 1
    assert "config error: config/agent.yaml autonomy must be 'draft'" in capsys.readouterr().err
    edit_agent_yaml(**{"autonomy": "draft", "intake.mode": "handoff",
                       "handoff.dir": str(tmp_path / "missing")})
    assert run_tool.main(["--once", "--provider", "mock"]) == 1
    err = capsys.readouterr().err
    assert "not found: run inbox-router-ai setup or set intake.mode: imap" in err and "Traceback" not in err


def test_list_show_and_id_prefix(tmp_path, capsys):
    settings, store = seeded(tmp_path)
    assert review_tool.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "4 item(s) waiting" in out and "still confirmed" in out
    item = next(i for i in store.list_items(status="needs_human") if "still confirmed" in i.payload["_summary"])
    assert review_tool.main(["show", item.id[:8]]) == 0
    shown = capsys.readouterr().out
    assert "PMS reservation: R-1042" in shown and "differs  status: notice canceled / PMS confirmed" in shown
    assert review_tool.main(["show", "zzzzzz"]) == 1
    assert "no single item starts with" in capsys.readouterr().err


def test_approve_and_reject_are_recorded_and_rewrite_the_done_file(tmp_path, capsys):
    root = tmp_path / "inbox-handoff"
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", root)
    edit_agent_yaml(**{"intake.mode": "handoff", "handoff.dir": str(root)})
    os.environ["AGENT_NOW"] = "2026-06-02T08:30:00Z"
    try:
        assert run_tool.main(["--once", "--provider", "mock"]) == 0
    finally:
        os.environ.pop("AGENT_NOW")
    settings = make_settings(tmp_path)
    store = make_store(settings)
    item = next(i for i in store.list_items(status="needs_human") if "R-1042" in i.payload["_summary"])
    assert review_tool.main(["approve", item.id, "--note", "canceled in the PMS"]) == 0
    assert store.get_item(item.id).review_status == "approved"
    done = next(p for p in (root / "done" / "ota").rglob("*.json") if item.external_id in p.name)
    data = json.loads(done.read_text())
    assert data["result"]["review_status"] == "approved" and data["history"][-1]["by"] == "human"
    other = next(i for i in store.list_items(status="needs_human"))
    assert review_tool.main(["reject", other.id, "--reason", "false alarm"]) == 0
    assert store.get_item(other.id).review_status == "rejected"
    capsys.readouterr()


def test_pms_note_waits_for_approval_and_shadow_blocks_the_write(tmp_path, capsys):
    settings, store = seeded(tmp_path, **{"ota.add_pms_note": True})
    pending = store.list_items(status="pending_review")
    assert len(pending) == 4 and all(i.draft["pms_note"] for i in pending)
    assert review_tool.main(["send"]) == 0
    assert "No approved PMS note" in capsys.readouterr().out          # nothing approved yet
    review_tool.main(["approve", pending[0].id])
    assert review_tool.main(["send"]) == 0
    out = capsys.readouterr().out
    assert "blocked" in out and "mode is shadow" in out
    assert store.get_item(pending[0].id).review_status == "approved"   # approval kept for go-live
    assert not (sub_data_dir("exports") / "pms_writes.csv").exists()


def test_live_mode_writes_only_the_approved_note_and_marks_it_sent(tmp_path, capsys, monkeypatch):
    settings, store = seeded(tmp_path, **{"ota.add_pms_note": True})
    pending = store.list_items(status="pending_review")
    monkeypatch.setenv("AGENT_MODE", "live")
    review_tool.main(["approve", pending[0].id])
    assert review_tool.main(["send"]) == 0
    assert "wrote PMS note on R-1001" in capsys.readouterr().out
    assert store.get_item(pending[0].id).review_status == "sent"
    rows = (sub_data_dir("exports") / "pms_writes.csv").read_text().splitlines()
    assert len(rows) == 2 and "add_note" in rows[1] and "[OTA booking new 4567890123 matched" in rows[1]
    assert review_tool.main(["send"]) == 0                              # nothing is written twice
    assert "No approved PMS note" in capsys.readouterr().out


def test_go_live_stale_clears_the_shadow_era_queue(tmp_path, capsys):
    settings, store = seeded(tmp_path)
    item = store.list_items(status="needs_human")[0]
    review_tool.main(["approve", item.id])
    assert review_tool.main(["stale"]) == 0
    assert store.counts().get("needs_human", 0) == 0 and store.counts().get("approved", 0) == 0
    assert store.counts()["stale"] == 4
