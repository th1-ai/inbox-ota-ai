"""The match ladder and every compare outcome. Pure functions: no store, no files."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ota_helpers import REPO_ROOT  # noqa: F401
from core.adapters.base import Guest, Reservation

import match_engine as M

NOW = datetime(2026, 6, 2, 9, 0, tzinfo=timezone.utc)
RECEIVED = NOW - timedelta(minutes=10)


def res(id, ext="", status="confirmed", cin="2026-06-12", cout="2026-06-15", last="Hale",
        source="Booking.com", room="King Room", total=612.0, cur="USD"):
    return Reservation(id=id, external_ref=ext, status=status, check_in=cin, check_out=cout,
                       room_type_name=room, source=source, total=total, currency=cur,
                       guest=Guest(last_name=last))


def notice(**kw):
    base = {"ota": "booking", "kind": "new", "ota_ref": "4567890123", "guest_name": "Marcus Hale",
            "check_in": "2026-06-12", "check_out": "2026-06-15", "room_type_text": "King Room",
            "total": 612.0, "currency": "USD"}
    return {**base, **kw}


def verdict(kind, n, match, *, received=RECEIVED, now=NOW, **kw):
    return M.compare(kind, n, match, label="Booking.com", now=now, received=received, **kw)


def test_ladder_prefers_the_booking_number_over_a_name_match():
    other = res("R-2", ext="", last="Hale")           # same name and dates, no number
    exact = res("R-1", ext="4567890123", last="Someone")
    m = M.find_match(notice(), [other, exact], ["booking"])
    assert (m.level, m.reservation.id) == ("exact", "R-1")


def test_strong_needs_source_name_and_both_dates():
    r = res("R-3", ext="")
    assert M.find_match(notice(), [r], ["booking"]).level == "strong"
    assert M.find_match(notice(), [res("R-3", source="Direct")], ["booking"]).level == "candidate"
    assert M.find_match(notice(check_out="2026-06-16"), [r], ["booking"]).level == "candidate"


def test_accents_and_case_are_folded_in_names():
    r = res("R-4", last="Fernández")
    m = M.find_match(notice(guest_name="LUCIA FERNANDEZ"), [r], ["booking"])
    assert m.level == "strong"


def test_candidate_is_listed_never_trusted_and_missing_is_missing():
    near = res("R-5", cin="2026-06-13", cout="2026-06-16", source="Direct")
    m = M.find_match(notice(), [near], ["booking"], tolerance_days=1)
    assert m.level == "candidate" and m.reservation is None and [c.id for c in m.candidates] == ["R-5"]
    assert M.find_match(notice(), [res("R-6", last="Other")], ["booking"]).level == "missing"


def test_new_booking_that_agrees_is_ok_and_dates_that_differ_are_a_mismatch():
    m = M.find_match(notice(), [res("R-1", ext="4567890123")], ["booking"])
    assert verdict("new", notice(), m).result == "ok"
    bad = M.find_match(notice(), [res("R-1", ext="4567890123", cout="2026-06-14")], ["booking"])
    v = verdict("new", notice(), bad)
    assert v.result == "mismatch" and v.differences[0]["field"] == "check_out"
    assert "check-out 15 Jun in the notice, 14 Jun in the PMS" in v.summary


def test_cancellation_still_live_in_pms_is_the_headline_mismatch():
    n = notice(kind="canceled", ota_ref="4567890456")
    live = M.find_match(n, [res("1042", ext="4567890456")], ["booking"])
    v = verdict("canceled", n, live)
    assert v.result == "mismatch" and v.reason == "still live in PMS"
    assert v.summary == "Booking.com 4567890456 canceled 2 Jun; PMS 1042 still confirmed"
    done = M.find_match(n, [res("1042", ext="4567890456", status="Cancelled")], ["booking"])
    assert verdict("canceled", n, done).result == "ok"          # status regex ^cancel+ed$


def test_cancellation_for_a_booking_not_in_the_pms_has_nothing_to_cancel():
    n = notice(kind="canceled", ota_ref="1111111111")
    v = verdict("canceled", n, M.find_match(n, [], ["booking"]))
    assert v.result == "ok" and "nothing to cancel" in v.summary


def test_modified_names_each_difference_room_and_total_too():
    r = res("R-7", ext="4567890123", room="Queen Double", total=500.0)
    n = notice(kind="modified")
    v = verdict("modified", n, M.find_match(n, [r], ["booking"]))
    assert v.result == "mismatch"
    assert {d["field"] for d in v.differences} == {"room_type", "total"}
    # an alias makes the OTA's room name equal to the PMS name
    ok = res("R-7", ext="4567890123", room="King Room", total=612.0)
    n2 = notice(kind="modified", room_type_text="Deluxe King - Non-Refundable")
    v2 = verdict("modified", n2, M.find_match(n2, [ok], ["booking"]),
                 room_aliases={"Deluxe King - Non-Refundable": "King Room"})
    assert v2.result == "ok"


def test_different_currencies_are_not_compared_and_say_so():
    r = res("R-8", ext="4567890123", total=500.0, cur="EUR")
    n = notice(kind="modified", total=612.0, currency="USD")
    v = verdict("modified", n, M.find_match(n, [r], ["booking"]))
    assert v.result == "ok" and any("currencies differ" in x for x in v.notes)


def test_new_booking_missing_waits_inside_the_grace_window_then_mismatches():
    m = M.find_match(notice(), [], ["booking"])
    early = verdict("new", notice(), m, now=RECEIVED + timedelta(minutes=10), grace_minutes=45)
    assert early.result == "waiting"
    late = verdict("new", notice(), m, now=RECEIVED + timedelta(minutes=50), grace_minutes=45)
    assert late.result == "mismatch" and late.reason == "not in PMS"


def test_guest_messages_disputes_and_payments_always_need_a_person():
    m = M.find_match(notice(), [res("R-1", ext="4567890123")], ["booking"])
    for kind in ("guest_message", "dispute", "payment"):
        v = verdict(kind, notice(kind=kind), m)
        assert v.result == "needs_human", kind
    assert verdict("dispute", notice(kind="dispute"), m).reason == "charge question: front office"
    assert verdict("review", notice(kind="review"), m).result == "skipped"


def test_stale_export_holds_everything_as_waiting_then_escalates():
    m = M.find_match(notice(), [res("R-1", ext="4567890123")], ["booking"])
    held = verdict("new", notice(), m, export_age_hours=9, max_export_age_hours=6)
    assert held.result == "waiting" and "refresh data/imports/reservations.csv" in held.reason
    old = verdict("new", notice(), m, received=NOW - timedelta(hours=30), export_age_hours=9,
                  max_export_age_hours=6, stale_escalate_hours=24)
    assert old.result == "needs_human"
    # a person-only kind is not held by a stale export
    assert verdict("dispute", notice(kind="dispute"), m, export_age_hours=9).result == "needs_human"


def test_money_follows_the_hotel_currency_not_a_hardcoded_euro():
    # a British persona (GBP) and a Norwegian one (NOK, space as thousands separator)
    import ota_parse as P
    gbp = res("R-9", ext="4567890123", total=500.0, cur="GBP")
    n = notice(kind="modified", total=612.0, currency="GBP")
    v = verdict("modified", n, M.find_match(n, [gbp], ["booking"]))
    assert "GBP 612.00 in the notice, GBP 500.00 in the PMS" in v.summary
    assert "EUR" not in v.summary and "USD" not in v.summary
    assert P.parse_money("NOK 1 020,00") == (1020.0, "NOK")
    nok = res("R-10", ext="4567890123", total=1000.0, cur="NOK")
    n2 = notice(kind="modified", total=1020.0, currency=None)           # the notice names no currency
    v2 = verdict("modified", n2, M.find_match(n2, [nok], ["booking"]))
    assert "NOK 1,020.00 in the notice, NOK 1,000.00 in the PMS" in v2.summary


def test_long_waits_read_as_hours_or_days():
    assert M.fmt_age(70) == "70 min" and M.fmt_age(300) == "5 h" and M.fmt_age(5000) == "3 days"
