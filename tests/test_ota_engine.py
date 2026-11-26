"""The whole loop on the shipped sample emails (provider=mock), plus the traps."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from ota_helpers import (T1, T2, REPO_ROOT, inbound_fixture, make_settings, make_store,  # noqa: F401
                         use_csv_pms)
from core.llm import LLMPendingInteractive
import engine
import run as run_tool


def by_summary(store, needle):
    rows = [i for i in store.list_items(limit=100) if needle in ((i.payload or {}).get("_summary") or "")]
    assert len(rows) == 1, (needle, [(i.review_status, (i.payload or {}).get("_summary")) for i in store.list_items(limit=100)])
    return rows[0]


@pytest.fixture
def loop(tmp_path):
    settings = make_settings(tmp_path)
    store = make_store(settings)
    code, stats = run_tool.main_pass(settings, store, limit=50, provider="mock", now=T1)
    yield settings, store, code, stats
    store.close()


def test_demo_loop_outcomes_on_the_twelve_sample_emails(loop):
    settings, store, code, stats = loop
    assert code == 0 and stats["processed"] == 12
    assert (stats["ok"], stats["mismatch"], stats["needs_human"], stats["waiting"], stats["skipped"]) == (4, 2, 2, 1, 3)
    counts = store.counts()
    assert counts == {"skipped": 7, "needs_human": 4, "new": 1}
    assert by_summary(store, "4567890456").review_status == "needs_human"       # cancel still live
    assert by_summary(store, "8801239999").review_status == "needs_human"       # dispute
    assert by_summary(store, "4567890777").review_status == "skipped"           # prose, matched strong


def test_no_guest_draft_is_ever_created_and_nothing_is_sent(loop):
    settings, store, *_ = loop
    for item in store.list_items(limit=100):
        draft = item.draft or {}
        assert "body" not in draft and "subject" not in draft and "to" not in draft
    assert not (REPO_ROOT / "data" / "exports" / "sent_email.jsonl").exists()
    from core.config import sub_data_dir
    assert not (sub_data_dir("exports") / "sent_email.jsonl").exists()
    assert not (sub_data_dir("exports") / "pms_writes.csv").exists()


def test_model_fallback_reads_the_prose_notice_and_classifies_the_unlabeled_one(loop):
    _, store, *_ = loop
    rows = store.db.execute("SELECT ota_ref, kind, parsed_by FROM ota_notices ORDER BY id").fetchall()
    parsed = {r["ota_ref"]: (r["kind"], r["parsed_by"]) for r in rows}
    assert parsed["4567890777"] == ("new", "llm")             # extract fallback
    assert parsed["8801235555"] == ("modified", "regex")      # kind from the model, fields by regex
    assert parsed["4567890123"] == ("new", "regex")


def test_rerun_is_idempotent_and_duplicates_are_skipped(loop):
    settings, store, *_ = loop
    before = store.counts(), store.db.execute("SELECT COUNT(*) n FROM ota_notices").fetchone()["n"]
    code, stats = run_tool.main_pass(settings, store, limit=50, provider="mock", now=T1)
    assert code == 0 and stats["processed"] == 0               # nothing new; the waiting one is not redone
    assert (store.counts(), store.db.execute("SELECT COUNT(*) n FROM ota_notices").fetchone()["n"]) == before
    dup = by_summary(store, "duplicate notice")
    assert dup.review_status == "skipped"


def test_waiting_notice_becomes_a_mismatch_after_the_grace_window(loop):
    settings, store, *_ = loop
    waiting = by_summary(store, "waiting 25 more min")
    assert waiting.review_status == "new"
    # still inside the window at 08:50: stays waiting, recheck counter moves
    ctx = engine.Context(settings, store, provider="mock", now=T1 + timedelta(minutes=10))
    assert [o.result for o, _ in engine.recheck(ctx)] == ["waiting"]
    ctx = engine.Context(settings, store, provider="mock", now=T2)
    results = engine.recheck(ctx)
    assert [o.result for o, _ in results] == ["mismatch"]
    item = store.get_item(waiting.id)
    assert item.review_status == "needs_human" and "not in the PMS after 70 min" in item.payload["_summary"]
    row = store.db.execute("SELECT result, recheck_count FROM ota_matches WHERE notice_id="
                           "(SELECT id FROM ota_notices WHERE item_id=?)", (waiting.id,)).fetchone()
    assert (row["result"], row["recheck_count"]) == ("mismatch", 2)


def test_new_booking_that_arrives_in_the_pms_while_waiting_is_filed_ok(tmp_path):
    settings = make_settings(tmp_path)
    store = make_store(settings)
    ctx = engine.Context(settings, store, provider="mock", now=T1)
    out = engine.process_notice(ctx, inbound_fixture("ota-05-new-not-in-pms"))
    assert out.result == "waiting"
    # the channel manager catches up: the PMS now has the booking
    path = REPO_ROOT / "fixtures" / "hotel" / "reservations.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows.append({"id": "R-2001", "external_ref": "4567890999", "status": "confirmed",
                 "check_in": "2026-08-01", "check_out": "2026-08-04", "source": "Booking.com",
                 "room_type_name": "Junior Suite", "total": 840.0, "currency": "USD",
                 "guest": {"first_name": "Sofia", "last_name": "Marin"}})
    d = tmp_path / "pms"
    d.mkdir()
    (d / "reservations.json").write_text(json.dumps(rows), encoding="utf-8")
    from core.config import AdapterConfig
    settings.systems.pms = AdapterConfig("mock", {"fixtures_dir": str(d)})
    out2 = engine.recheck(engine.Context(settings, store, provider="mock", now=T1 + timedelta(minutes=20)))
    assert [(o.result, o.review_status) for o, _ in out2] == [("ok", "skipped")]


def test_dry_run_writes_no_business_rows_and_does_not_trip_on_a_second_run(tmp_path):
    settings = make_settings(tmp_path)
    settings.dry_run = True
    store = make_store(settings)
    for _ in range(2):
        code, stats = run_tool.main_pass(settings, store, limit=50, provider="mock", now=T1)
        assert code == 0 and stats["processed"] == 12
    assert store.counts() == {}
    assert store.db.execute("SELECT COUNT(*) n FROM ota_notices").fetchone()["n"] == 0
    assert store.db.execute("SELECT COUNT(*) n FROM ota_matches").fetchone()["n"] == 0
    runs = store.db.execute("SELECT stats_json FROM runs").fetchall()
    assert runs and all(json.loads(r["stats_json"]).get("dry_run") for r in runs)   # the one allowed row
    assert not (tmp_path / "inbox-handoff").exists()


def test_interactive_retry_resumes_at_the_stage_that_paused(tmp_path):
    """classify answered, extract pends: the retry must not ask classify again."""
    from core.config import sub_data_dir
    settings = make_settings(tmp_path, provider="interactive")
    store = make_store(settings)
    inbound = inbound_fixture("ota-06-prose-new")
    inbound["subject"] = "A note about your property"            # no kind pattern: model classifies
    inbound["fixture_id"] = "retry-case"
    ctx = engine.Context(settings, store, provider="interactive", now=T1)
    pending = sub_data_dir("pending")

    with pytest.raises(LLMPendingInteractive) as first:
        engine.process_notice(ctx, inbound)
    assert first.value.pending_id == "classify_notice-retry-case"
    first.value.answer_path.write_text(json.dumps({"kind": "new", "confidence": 0.9}))

    with pytest.raises(LLMPendingInteractive) as second:           # now extract pends
        engine.process_notice(ctx, inbound)
    assert second.value.pending_id == "extract-retry-case"
    item = store.get_by_external("email", inbound["dedup_key"])
    assert item.review_status == "new" and item.payload["_kind"]["kind"] == "new"
    assert not (pending / "classify_notice-retry-case.prompt.md").exists()   # not asked again
    second.value.answer_path.write_text(json.dumps({
        "ota_ref": "4567890777", "guest_name": "Liam Castellanos", "check_in": "2026-06-14",
        "check_out": "2026-06-17", "room_type_text": "King Room", "total": 705.0, "currency": "USD"}))

    out = engine.process_notice(ctx, inbound)
    assert out.result == "ok" and out.item.review_status == "skipped"


def test_model_unsure_about_the_kind_goes_to_a_person(tmp_path):
    settings = make_settings(tmp_path, provider="interactive")
    store = make_store(settings)
    inbound = inbound_fixture("ota-07-unlabeled-update")
    inbound["fixture_id"] = "unsure"
    ctx = engine.Context(settings, store, provider="interactive", now=T1)
    with pytest.raises(LLMPendingInteractive) as exc:
        engine.process_notice(ctx, inbound)
    exc.value.answer_path.write_text(json.dumps({"kind": "modified", "confidence": 0.3}))
    out = engine.process_notice(ctx, inbound)
    assert out.review_status == "needs_human" and "could not tell what kind" in out.summary


def test_csv_pms_that_is_too_old_holds_every_result_as_waiting(tmp_path):
    settings = make_settings(tmp_path)
    use_csv_pms(settings, tmp_path, age_hours=9)
    store = make_store(settings)
    ctx = engine.Context(settings, store, provider="mock", now=T1)
    # the export file is 9 h older than the real clock; judge against the real "now"
    from datetime import datetime, timezone
    ctx.now = datetime.now(timezone.utc)
    inbound = inbound_fixture("ota-01-new-exact")
    inbound["received_at"] = (ctx.now - timedelta(hours=1)).isoformat()
    out = engine.process_notice(ctx, inbound)
    assert out.result == "waiting" and "PMS export is 9 h old" in out.summary
    assert out.item.review_status == "new"
    # a notice that is also older than ota.stale_escalate_hours stops waiting and asks a person
    old = inbound_fixture("ota-02-cancel-still-live")
    old["received_at"] = (ctx.now - timedelta(hours=30)).isoformat()
    assert engine.process_notice(ctx, old).review_status == "needs_human"


def test_a_missing_csv_export_stops_the_run_instead_of_calling_everything_a_mismatch(tmp_path):
    from core.adapters.base import AdapterNotConfigured
    from core.config import AdapterConfig
    settings = make_settings(tmp_path)
    settings.systems.pms = AdapterConfig("csv", {"imports_dir": str(tmp_path / "nowhere")})
    store = make_store(settings)
    ctx = engine.Context(settings, store, provider="mock", now=T1)
    with pytest.raises(AdapterNotConfigured):
        engine.process_notice(ctx, inbound_fixture("ota-01-new-exact"))


def test_pms_note_is_proposed_only_when_enabled_and_waits_for_a_person(tmp_path):
    settings = make_settings(tmp_path, ota__add_pms_note=True)
    store = make_store(settings)
    ctx = engine.Context(settings, store, provider="mock", now=T1)
    out = engine.process_notice(ctx, inbound_fixture("ota-01-new-exact"))
    assert out.review_status == "pending_review" and out.handoff_outcome == "drafted"
    assert out.item.draft["pms_note"] == "[OTA booking new 4567890123 matched 2026-06-02]"


def test_a_matched_notice_needs_nobody_when_pms_notes_are_off(tmp_path):
    settings = make_settings(tmp_path)
    out = engine.process_notice(engine.Context(settings, make_store(settings), provider="mock", now=T1),
                                inbound_fixture("ota-01-new-exact"))
    assert (out.review_status, out.handoff_outcome) == ("skipped", "skipped")
    assert out.item.draft["pms_note"] is None
