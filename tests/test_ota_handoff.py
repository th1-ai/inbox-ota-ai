"""The inbox-handoff/1 contract: keys, intake choice, claims, files, and both intake modes."""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timedelta, timezone

import pytest

from ota_helpers import (T1, REPO_ROOT, init_folder, make_settings, make_store)  # noqa: F401
from core.store import Store
import handoff as H
import intake
import run as run_tool

NOW = datetime(2026, 6, 2, 8, 30, tzinfo=timezone.utc)      # router heartbeat in the fixture: 08:25


def folder_from_fixture(tmp_path):
    dest = tmp_path / "inbox-handoff"
    shutil.copytree(REPO_ROOT / "fixtures" / "handoff", dest)
    return dest


def sha16(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- keys

def test_dedup_key_follows_the_contract_formula():
    msg = {"message_id_header": "<A1B2@Mail.Example.com>"}
    assert H.dedup_key(msg, "Reservations@Example.com") == sha16(
        "reservations@example.com\na1b2@mail.example.com")
    # without a Message-ID the key comes from sender, subject, time and the first 500 body chars
    bare = {"message_id_header": "", "from_email": "Dana@Example.com", "subject": "Hi",
            "received_at": "2026-06-02T08:11:40Z", "body_text": "x" * 600}
    assert H.dedup_key(bare, "r@example.com") == sha16(
        "dana@example.com\nHi\n2026-06-02T08:11:40Z\n" + "x" * 500)
    assert H.make_handoff_id("3f9a2c1b7d4e8a90", 2) == "ho_3f9a2c1b7d4e8a90_2"
    assert H.thread_key("<A1B2@x.com>") == sha16("a1b2@x.com")


# ---------------------------------------------------------------- intake choice

def test_intake_modes_and_the_one_line_error(tmp_path):
    s = make_settings(tmp_path)
    s.agent["intake"]["mode"] = "handoff"
    with pytest.raises(H.HandoffError) as exc:
        H.resolve_intake(s)
    assert str(exc.value) == (f"handoff folder {tmp_path / 'inbox-handoff'} not found: "
                              "run inbox-router-ai setup or set intake.mode: imap")
    s.agent["intake"]["mode"] = "imap"
    assert H.resolve_intake(s) == "imap"


def test_auto_picks_handoff_only_while_the_router_is_alive(tmp_path):
    folder_from_fixture(tmp_path)
    s = make_settings(tmp_path)
    s.agent["intake"]["mode"] = "auto"
    assert H.resolve_intake(s, now=NOW) == "handoff"                          # seen 5 min ago
    assert H.resolve_intake(s, now=NOW + timedelta(minutes=30)) == "imap"     # stale (limit 15)
    (tmp_path / "inbox-handoff" / "CONTRACT").write_text("inbox-handoff/2\n")
    assert H.resolve_intake(s, now=NOW) == "imap"                             # other contract
    other = make_settings(tmp_path / "none")
    other.agent["intake"]["mode"] = "auto"
    assert H.resolve_intake(other, now=NOW) == "imap"                         # no folder at all


# ---------------------------------------------------------------- claims

def test_claims_are_exclusive_and_idempotent_for_the_owner(tmp_path):
    s = make_settings(tmp_path)
    init_folder(s)
    assert H.claim_email("abc123", "inbox-ota-ai", "ho_abc123_1", s) is True
    assert H.claim_email("abc123", "inbox-ota-ai", "ho_abc123_1", s) is True      # retry by owner
    assert H.claim_email("abc123", "inbox-enquiry-ai", "ho_abc123_1", s) is False  # someone else
    assert H.claim_owner("abc123", s) == "inbox-ota-ai"
    claim = read(tmp_path / "inbox-handoff" / "claims" / "abc123.json")
    assert set(claim) == {"dedup_key", "owner", "handoff_id", "at"}


def test_no_folder_means_no_claim_file_and_no_heartbeat(tmp_path):
    s = make_settings(tmp_path)
    assert H.claim_email("abc", "inbox-ota-ai", "", s) is True
    assert H.write_heartbeat("ota", s) is False
    assert not (tmp_path / "inbox-handoff").exists()


def test_heartbeat_has_the_contract_fields(tmp_path):
    s = make_settings(tmp_path)
    init_folder(s)
    assert H.write_heartbeat("ota", s, now=NOW)
    beat = read(tmp_path / "inbox-handoff" / "agents" / "ota.heartbeat.json")
    assert beat == {"at": "2026-06-02T08:30:00Z", "slug": "inbox-ota-ai", "version": H.VERSION,
                    "mode": "shadow"}


# ---------------------------------------------------------------- the files

def test_claim_next_renames_into_claimed_and_resumes_on_the_next_call(tmp_path):
    root = folder_from_fixture(tmp_path)
    s = make_settings(tmp_path)
    got = H.claim_next("ota", s, now=NOW)
    assert len(got) == 4
    assert not list((root / "queue" / "ota").glob("*.json"))
    assert len(list((root / "claimed" / "ota").glob("*.json"))) == 4
    assert all(read(h.path)["status"] == "claimed" for h in got)
    again = H.claim_next("ota", s, now=NOW)                  # a crashed pass is resumed, not requeued
    assert sorted(h.handoff_id for h in again) == sorted(h.handoff_id for h in got)


def test_foreign_contract_and_expired_files_are_left_untouched(tmp_path):
    root = folder_from_fixture(tmp_path)
    s = make_settings(tmp_path)
    files = sorted((root / "queue" / "ota").glob("*.json"))
    odd = read(files[0])
    odd["contract"] = "inbox-handoff/9"
    files[0].write_text(json.dumps(odd))
    old = read(files[1])
    old["expires_at"] = "2026-06-02T08:00:00Z"
    files[1].write_text(json.dumps(old))
    got = H.claim_next("ota", s, now=NOW)
    assert len(got) == 2
    assert files[0].exists() and files[1].exists()


def test_dry_run_claims_nothing_and_writes_nothing(tmp_path):
    root = folder_from_fixture(tmp_path)
    s = make_settings(tmp_path)
    s.dry_run = True
    before = sorted(p.name for p in root.rglob("*") if p.is_file())
    got = H.claim_next("ota", s, now=NOW)
    assert len(got) == 4
    assert H.write_heartbeat("ota", s) is False
    assert H.claim_email("zzz", "inbox-ota-ai", "", s) is True and not (root / "claims" / "zzz.json").exists()
    assert H.finish(got[0], {"outcome": "skipped", "summary": "x"}, s) is None
    assert sorted(p.name for p in root.rglob("*") if p.is_file()) == before


def test_finish_and_return_write_the_contract_shapes(tmp_path):
    root = folder_from_fixture(tmp_path)
    s = make_settings(tmp_path)
    a, b = H.claim_next("ota", s, now=NOW)[:2]
    done = H.finish(a, {"outcome": "needs_human", "item_id": "42", "review_status": "needs_human",
                        "summary": "x"}, s, now=NOW)
    assert done == root / "done" / "ota" / "2026-06-02" / f"{a.handoff_id}.json"
    data = read(done)
    assert data["status"] == "done" and data["result"]["outcome"] == "needs_human"
    assert data["result"]["by"] == "inbox-ota-ai" and data["history"][-1]["status"] == "done"
    assert not (root / "claimed" / "ota" / f"{a.handoff_id}.json").exists()
    ret = H.return_to_router(b, "not an OTA notice", s, now=NOW)
    assert ret == root / "returned" / f"{b.handoff_id}.json"
    assert read(ret)["status"] == "returned" and read(ret)["result"]["summary"] == "not an OTA notice"
    assert not list((root / "tmp").glob("*.tmp"))             # atomic writes leave no staging file


def test_threads_and_quotes_round_trip(tmp_path):
    s = make_settings(tmp_path)
    init_folder(s)
    assert H.register_thread("<m1@x.com>", "enquiry", "7", "Q-ENQ-20260602-0001", s, now=NOW)
    rec = H.known_thread(["<other@x.com>", "<m1@x.com>"], s)
    assert rec["agent"] == "enquiry" and rec["quote_id"] == "Q-ENQ-20260602-0001"
    store = make_store(s)
    qid = H.make_quote_id(store, "enq", "2026-06-02")
    assert qid == "Q-ENQ-20260602-0001"
    H.write_quote({"quote_id": qid, "agent": "enquiry", "guest_email": "g@example.com"}, s, now=NOW)
    assert [q["quote_id"] for q in H.read_quotes("open", s)] == [qid]
    H.update_quote(qid, s, now=NOW, status="replied")
    assert H.read_quotes("open", s) == [] and H.read_quotes("replied", s)[0]["shadow"] is True
    with pytest.raises(H.HandoffError):
        H.update_quote("../escape", s)


# ---------------------------------------------------------------- both intake modes

def _run_handoff(tmp_path, db):
    s = make_settings(tmp_path)
    s.agent["intake"]["mode"] = "auto"
    store = Store(s, path=db)
    import engine
    engine.ensure_schema(store)
    code, stats = run_tool.main_pass(s, store, limit=50, provider="mock", now=NOW)
    return s, store, code, stats


def test_handoff_mode_end_to_end_writes_done_returned_and_heartbeat(tmp_path):
    root = folder_from_fixture(tmp_path)
    s, store, code, stats = _run_handoff(tmp_path, tmp_path / "h.db")
    assert code == 0 and stats["ok"] == 1 and stats["mismatch"] == 2
    assert not list((root / "queue" / "ota").glob("*.json"))
    assert not list((root / "claimed" / "ota").glob("*.json"))
    done = {read(p)["result"]["outcome"] for p in (root / "done" / "ota").rglob("*.json")}
    assert done == {"skipped", "needs_human"}
    returned = list((root / "returned").glob("*.json"))
    assert len(returned) == 1 and "not a known OTA" in read(returned[0])["result"]["summary"]
    assert read(root / "agents" / "ota.heartbeat.json")["slug"] == "inbox-ota-ai"
    item = store.get_by_external("email", read(next((root / "done" / "ota").rglob("*.json")))["dedup_key"])
    assert item.review_status in ("skipped", "needs_human")


def test_the_same_email_makes_the_same_item_in_both_modes(tmp_path):
    folder_from_fixture(tmp_path / "h")
    sh, storeh, *_ = _run_handoff(tmp_path / "h", tmp_path / "h.db")
    si = make_settings(tmp_path / "i")
    storei = Store(si, path=tmp_path / "i.db")
    import engine
    engine.ensure_schema(storei)
    run_tool.main_pass(si, storei, limit=50, provider="mock", now=NOW)
    for stem in ("ota-01-new-exact", "ota-02-cancel-still-live", "ota-03-expedia-dates-changed"):
        mid = json.loads((REPO_ROOT / "fixtures" / "inbound" / f"{stem}.json").read_text())["message_id"]
        key = H.dedup_key({"message_id_header": mid}, "reservations@example.com")
        a, b = storeh.get_by_external("email", key), storei.get_by_external("email", key)
        assert a is not None and b is not None, stem
        assert (a.intent, a.review_status) == (b.intent, b.review_status)
        assert a.payload["_summary"] == b.payload["_summary"]
        drop = {"intake", "handoff_id", "attachments", "language"}
        assert {k: v for k, v in a.payload.items() if k not in drop and not k.startswith("_")} == \
               {k: v for k, v in b.payload.items() if k not in drop and not k.startswith("_")}
    assert a.payload["intake"] == "handoff" and b.payload["intake"] == "imap"


def test_a_double_feed_cannot_make_two_items(tmp_path):
    folder_from_fixture(tmp_path)
    s, store, *_ = _run_handoff(tmp_path, tmp_path / "h.db")
    s.agent["intake"]["mode"] = "imap"
    run_tool.main_pass(s, store, limit=50, provider="mock", now=NOW)      # same emails by IMAP now
    keys = [r["external_id"] for r in store.db.execute("SELECT external_id FROM items").fetchall()]
    assert len(keys) == len(set(keys)) == 12          # 4 by handoff + 8 by IMAP, none twice


def test_another_agents_claim_stops_this_one_in_imap_mode(tmp_path):
    s = make_settings(tmp_path)
    init_folder(s)
    mid = "<ota-01-new-exact@booking.example.com>"
    key = H.dedup_key({"message_id_header": mid}, "reservations@example.com")
    assert H.claim_email(key, "inbox-router-ai", f"ho_{key}_1", s)
    store = make_store(s)
    got = intake.gather(s, store, now=NOW)
    assert key not in {i["dedup_key"] for i in got.inbound}
