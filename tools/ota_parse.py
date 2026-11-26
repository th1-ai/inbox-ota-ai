"""tools/ota_parse.py - read one OTA notification email without a model.

Pure functions, no I/O. Everything a hotel might need to adjust (sender domains,
subject patterns, field patterns) is read from `config/agent.yaml: ota`, never
hard-coded here. A model is only the fallback, see tools/engine.py.

    identify_ota("noreply@booking.example.com", sources)  -> "booking"
    classify_by_pattern("booking", subject, body, patterns, order) -> "canceled"
    parse_fields("expedia", subject, body, patterns)  -> {"ota_ref": "8801...", ...}
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date
from typing import Any

KINDS = ("new", "modified", "canceled", "guest_message", "dispute", "payment",
         "review", "other")
FIELDS = ("ota_ref", "guest_name", "check_in", "check_out", "room_type_text",
          "total", "currency")

_MONTHS = {
    "jan": 1, "january": 1, "ene": 1, "enero": 1,
    "feb": 2, "february": 2, "febrero": 2,
    "mar": 3, "march": 3, "marzo": 3,
    "apr": 4, "april": 4, "abr": 4, "abril": 4,
    "may": 5, "mayo": 5,
    "jun": 6, "june": 6, "junio": 6,
    "jul": 7, "july": 7, "julio": 7,
    "aug": 8, "august": 8, "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "septiembre": 9, "setiembre": 9,
    "oct": 10, "october": 10, "octubre": 10,
    "nov": 11, "november": 11, "noviembre": 11,
    "dec": 12, "december": 12, "dic": 12, "diciembre": 12,
}
_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP"}


def fold(text: str) -> str:
    """Lower-case, accent-free, single-spaced. For every name comparison."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip().lower()


def domain_of(address: str) -> str:
    return str(address or "").rpartition("@")[2].strip().lower().strip(">")


def domain_matches(domain: str, allowed: list[str]) -> bool:
    """True when ``domain`` is one of ``allowed`` or a subdomain of one."""
    domain = (domain or "").lower()
    return any(domain == d.lower() or domain.endswith("." + d.lower()) for d in allowed or [])


def identify_ota(from_email: str, sources: dict[str, list[str]]) -> str | None:
    """Which OTA sent this? ``sources`` is ``ota.sources`` (code -> domains)."""
    domain = domain_of(from_email)
    for code, domains in (sources or {}).items():
        if domain_matches(domain, list(domains or [])):
            return code
    return None


def body_hash(text: str) -> str:
    """First 16 hex chars of sha256 over the whitespace-collapsed body."""
    collapsed = re.sub(r"\s+", " ", text or "").strip()
    return hashlib.sha256(collapsed.encode("utf-8")).hexdigest()[:16]


def _headline(body: str, lines: int = 3) -> str:
    return "\n".join([ln for ln in (body or "").splitlines() if ln.strip()][:lines])


def classify_by_pattern(ota: str, subject: str, body: str, patterns: dict,
                        order: list[str]) -> str | None:
    """First kind (in ``order``) with a subject hit, else a headline hit, else None."""
    subject_pats = ((patterns or {}).get(ota) or {}).get("subject") or {}
    for text in (subject or "", _headline(body)):
        for kind in order:
            for pat in subject_pats.get(kind) or []:
                if re.search(pat, text, re.I):
                    return kind
    return None


# --------------------------------------------------------------------------
# dates and money
# --------------------------------------------------------------------------
def parse_date(text: str | None) -> str | None:
    """ISO date from '2026-06-12', '12 Jun 2026', 'June 12, 2026', '12 de junio de 2026'."""
    if not text:
        return None
    raw = fold(text)
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
    candidates: list[tuple[int, int, int]] = []
    if m:
        candidates.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:de\s+)?([a-z]{3,9})\.?,?\s+(?:de\s+)?(\d{4})", raw)
    if m and m.group(2) in _MONTHS:
        candidates.append((int(m.group(3)), _MONTHS[m.group(2)], int(m.group(1))))
    m = re.search(r"([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", raw)
    if m and m.group(1) in _MONTHS:
        candidates.append((int(m.group(3)), _MONTHS[m.group(1)], int(m.group(2))))
    for y, mo, d in candidates:
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            continue
    return None


def parse_money(text: str | None) -> tuple[float | None, str | None]:
    """('USD 1,020.00' | '$612.00' | '612,50 EUR' | '1.020,00 EUR') -> (amount, currency)."""
    if not text:
        return None, None
    currency = None
    for sym, code in _SYMBOLS.items():
        if sym in text:
            currency = code
    m = re.search(r"\b([A-Z]{3})\b", text)
    if m:
        currency = m.group(1)
    num = re.search(r"\d[\d.,\s]*\d|\d", text)
    if not num:
        return None, currency
    s = num.group(0).replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = head.replace(",", "") + "." + tail if len(tail) <= 2 else s.replace(",", "")
    try:
        return round(float(s), 2), currency
    except ValueError:
        return None, currency


# --------------------------------------------------------------------------
# fields
# --------------------------------------------------------------------------
def _first(patterns: list[str], text: str) -> str | None:
    for pat in patterns or []:
        m = re.search(pat, text, re.I | re.M)
        if m:
            return m.group(1).strip()
    return None


def parse_fields(ota: str, subject: str, body: str, patterns: dict) -> dict[str, Any]:
    """Regex extraction. Every key in FIELDS is present; a miss is ``None``."""
    spec = (((patterns or {}).get(ota)) or {}).get("fields") or {}
    ref = _first(spec.get("ota_ref") or [], body or "") or _first(
        spec.get("ota_ref") or [], subject or "") or _first(
        spec.get("ota_ref_subject") or [], subject or "")
    total, currency = parse_money(_first(spec.get("total") or [], body or ""))
    return {
        "ota_ref": ref,
        "guest_name": _first(spec.get("guest_name") or [], body or ""),
        "check_in": parse_date(_first(spec.get("check_in") or [], body or "")),
        "check_out": parse_date(_first(spec.get("check_out") or [], body or "")),
        "room_type_text": _first(spec.get("room_type_text") or [], body or ""),
        "total": total,
        "currency": currency,
    }


def missing_required(kind: str, fields: dict) -> list[str]:
    """``ota_ref`` for every kind; both dates for ``new`` and ``modified``."""
    need = ["ota_ref"]
    if kind in ("new", "modified"):
        need += ["check_in", "check_out"]
    return [k for k in need if not fields.get(k)]


def clean_ref(value: Any) -> str | None:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits or None


def merge_llm_fields(regex_fields: dict, llm: dict) -> dict:
    """Keep every regex hit; fill only the gaps from the model's answer."""
    out = dict(regex_fields)
    for key in FIELDS:
        if out.get(key) in (None, ""):
            value = llm.get(key)
            if key in ("check_in", "check_out"):
                value = parse_date(value)
            elif key == "ota_ref":
                value = clean_ref(value)
            out[key] = value if value not in ("",) else None
    return out
