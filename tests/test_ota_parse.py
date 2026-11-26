"""OTA recognition, notice kinds and field parsing: regexes only, no model."""

from __future__ import annotations

import json

from ota_helpers import REPO_ROOT  # noqa: F401  (sets sys.path)
from core.config import load_settings

import ota_parse as P


def _agent():
    return load_settings().agent


def _mail(stem):
    return json.loads((REPO_ROOT / "fixtures" / "inbound" / f"{stem}.json").read_text(encoding="utf-8"))


def test_identify_ota_by_domain_and_subdomain():
    sources = _agent()["ota"]["sources"]
    assert P.identify_ota("noreply@booking.example.com", sources) == "booking"
    assert P.identify_ota("x@mail.expedia.com", sources) == "expedia"        # subdomain
    assert P.identify_ota("x@notbooking.com", sources) is None                 # not a suffix trick
    assert P.identify_ota("dana@example.com", sources) is None


def test_notice_kind_patterns_for_every_kind():
    ota = _agent()["ota"]
    cases = {
        "New booking (4567890123) for The Marlow House": "new",
        "Reservation modified - Itinerary 8801234567": "modified",
        "Cancellation: booking 4567890456": "canceled",
        "Message from Noah Pereira about booking 4567890321": "guest_message",
        "Charge dispute opened for itinerary 8801239999": "dispute",
        "Your payout for May": "payment",
        "Rate your recent guest review": "review",
        "Reserva cancelada: 4567890654": "canceled",          # Spanish default
    }
    for subject, kind in cases.items():
        got = P.classify_by_pattern("booking", subject, "", ota["patterns"], ota["kind_order"])
        assert got == kind, (subject, got)


def test_no_pattern_hit_returns_none_so_the_model_decides():
    ota = _agent()["ota"]
    mail = _mail("ota-07-unlabeled-update")
    assert P.classify_by_pattern("expedia", mail["subject"], mail["body"], ota["patterns"],
                                 ota["kind_order"]) is None


def test_dispute_beats_cancel_when_both_words_appear():
    ota = _agent()["ota"]
    got = P.classify_by_pattern("booking", "Dispute after cancellation", "", ota["patterns"],
                                ota["kind_order"])
    assert got == "dispute"


def test_regex_parse_booking_and_expedia_fields():
    ota = _agent()["ota"]
    b = _mail("ota-01-new-exact")
    f = P.parse_fields("booking", b["subject"], b["body"], ota["patterns"])
    assert (f["ota_ref"], f["guest_name"], f["check_in"], f["check_out"]) == (
        "4567890123", "Marcus Hale", "2026-06-12", "2026-06-15")
    assert (f["room_type_text"], f["total"], f["currency"]) == ("King Room", 612.0, "USD")
    e = _mail("ota-03-expedia-dates-changed")
    g = P.parse_fields("expedia", e["subject"], e["body"], ota["patterns"])
    assert (g["ota_ref"], g["check_in"], g["total"]) == ("8801234567", "2026-07-05", 1020.0)


def test_spanish_notice_parses_with_accents_and_month_names():
    ota = _agent()["ota"]
    s = _mail("ota-11-cancel-es")
    f = P.parse_fields("booking", s["subject"], s["body"], ota["patterns"])
    assert f["ota_ref"] == "4567890654" and f["guest_name"] == "Lucía Fernández"
    assert (f["check_in"], f["check_out"]) == ("2026-06-20", "2026-06-22")


def test_missing_required_fields_trigger_the_model_fallback():
    ota = _agent()["ota"]
    prose = _mail("ota-06-prose-new")
    f = P.parse_fields("booking", prose["subject"], prose["body"], ota["patterns"])
    assert f["ota_ref"] is None and f["check_in"] is None
    assert P.missing_required("new", f) == ["ota_ref", "check_in", "check_out"]
    assert P.missing_required("canceled", f) == ["ota_ref"]          # dates only for new/modified
    assert P.missing_required("guest_message", {"ota_ref": "1"}) == []


def test_merge_keeps_regex_hits_and_fills_only_gaps():
    regex = {"ota_ref": "111111111", "guest_name": None, "check_in": None, "check_out": None,
             "room_type_text": None, "total": None, "currency": None}
    llm = {"ota_ref": "999999999", "guest_name": "A B", "check_in": "14 June 2026",
           "check_out": "2026-06-17", "room_type_text": None, "total": 5.0, "currency": "USD"}
    out = P.merge_llm_fields(regex, llm)
    assert out["ota_ref"] == "111111111"             # a regex hit is never overwritten
    assert out["check_in"] == "2026-06-14" and out["guest_name"] == "A B"


def test_money_and_date_formats():
    assert P.parse_money("USD 1,020.00") == (1020.0, "USD")
    assert P.parse_money("€ 1.020,00") == (1020.0, "EUR")
    assert P.parse_money("612,50 EUR") == (612.5, "EUR")
    assert P.parse_date("June 5, 2026") == "2026-06-05"
    assert P.parse_date("20 de junio de 2026") == "2026-06-20"
    assert P.parse_date("not a date") is None


def test_body_hash_ignores_whitespace_only_changes():
    assert P.body_hash("a  b\n c") == P.body_hash("a b c")
    assert P.body_hash("a b c") != P.body_hash("a b d")
