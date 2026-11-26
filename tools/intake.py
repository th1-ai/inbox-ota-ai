"""tools/intake.py - get this agent's emails, from the router or from a mailbox.

Both paths end in the same `inbound` dict (one shape, see `inbound_from_message`),
so the engine cannot tell them apart and the same email makes the same item:
`items.source = "email"`, `items.external_id = dedup_key`.

    handoff mode  claim files from queue/ota/ (tools/handoff.py)
    imap mode     read each mailbox READ-ONLY, apply the shared prefilter (12.8),
                  then this agent's gate: the sender must be an OTA domain

This agent's gate is deterministic (a domain list), so no model is asked and
`intake.gate_confidence` is unused here. Nothing is ever marked read, moved or
deleted: the mailbox stays the team's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.adapters import get_email
from core.adapters.base import EmailMessage, save_attachments
from core.config import Settings, sub_data_dir
from core.i18n import detect_from_text

import handoff
from ota_parse import domain_matches, domain_of

AUTO_SUBJECT = re.compile(
    r"^\s*(auto(matic)?[ -]?reply|out of office|undeliverable|delivery status notification|"
    r"mail delivery failed)", re.I)


@dataclass
class Mailbox:
    name: str
    address: str
    adapter: Any


@dataclass
class Gathered:
    """What one pass will work on."""

    mode: str = "imap"
    inbound: list[dict] = field(default_factory=list)
    handoffs: dict[str, handoff.Handoff] = field(default_factory=dict)   # dedup_key -> file


# --------------------------------------------------------------------------
# mailboxes
# --------------------------------------------------------------------------
def mailbox_adapters(settings: Settings) -> list[Mailbox]:
    """One adapter per entry of ``mailboxes:``. A mock or Gmail setup has exactly one."""
    entries = settings.agent_get("mailboxes", []) or [
        {"name": "reservations", "address": settings.hotel.email, "env_prefix": ""}]
    adapter_name = settings.systems.email.adapter
    if adapter_name != "imap":
        first = entries[0]
        return [Mailbox(str(first.get("name") or "reservations"),
                        str(first.get("address") or settings.hotel.email), get_email(settings))]
    from core.adapters.email_imap import ImapEmail
    return [Mailbox(str(e.get("name") or "mailbox"), str(e.get("address") or ""),
                    ImapEmail.for_mailbox(settings, env_prefix=str(e.get("env_prefix") or ""),
                                          name=str(e.get("name") or ""),
                                          address=str(e.get("address") or "")))
            for e in entries]


def own_addresses(settings: Settings) -> set[str]:
    addrs = {settings.hotel.email.lower()}
    for e in settings.agent_get("mailboxes", []) or []:
        addrs.add(str(e.get("address") or "").lower())
    return {a for a in addrs if a}


# --------------------------------------------------------------------------
# the shared prefilter (section 12.8) - same rules in all nine repos
# --------------------------------------------------------------------------
def prefilter(msg: EmailMessage, settings: Settings) -> str | None:
    """A reason to ignore this email, or None. OTA sender domains are never ignored."""
    ota_domains = list(settings.agent_get("ota.sender_domains", []) or [])
    if domain_matches(domain_of(msg.from_email), ota_domains):
        return None
    headers = {k.lower(): str(v or "") for k, v in ((msg.extra or {}).get("headers") or {}).items()}
    auto = headers.get("auto-submitted", "").strip().lower()
    if auto and auto != "no":
        return "auto mail (Auto-Submitted)"
    if headers.get("x-autoreply") or headers.get("x-autorespond"):
        return "auto mail (X-Autoreply)"
    if re.match(r"^(bulk|junk|list)\b", headers.get("precedence", "").strip(), re.I):
        return "auto mail (Precedence)"
    if AUTO_SUBJECT.match(msg.subject or ""):
        return "auto mail (subject)"
    if (msg.from_email or "").lower() in own_addresses(settings):
        return "our own mail"
    if headers.get("list-unsubscribe"):
        refs = [x for x in re.findall(r"<[^>]+>", " ".join(
            [msg.in_reply_to or "", msg.references or "", headers.get("in-reply-to", ""),
             headers.get("references", "")]))]
        if not handoff.known_thread(refs, settings):
            return "newsletter (List-Unsubscribe)"
    return None


def gate(msg_from: str, settings: Settings) -> str | None:
    """None when the sender is an OTA domain, else the reason this agent skips it."""
    domains = list(settings.agent_get("ota.sender_domains", []) or [])
    if domain_matches(domain_of(msg_from), domains):
        return None
    return f"sender {domain_of(msg_from) or '?'} is not an OTA domain (ota.sender_domains)"


# --------------------------------------------------------------------------
# the one inbound shape
# --------------------------------------------------------------------------
def inbound_from_message(msg: EmailMessage, mailbox: Mailbox, key: str,
                         attachments: list[dict] | None = None) -> dict:
    headers = {k: str(v or "") for k, v in ((msg.extra or {}).get("headers") or {}).items()}
    return {
        "dedup_key": key,
        "mailbox": {"name": mailbox.name, "address": mailbox.address},
        "message_id_header": msg.message_id_header or "",
        "thread_id": _thread_root(msg, headers),
        "in_reply_to": msg.in_reply_to or headers.get("In-Reply-To", ""),
        "references": msg.references or headers.get("References", ""),
        "from_email": (msg.from_email or "").lower(),
        "from_name": msg.from_name or "",
        "to": list(msg.to or []), "cc": list(msg.cc or []),
        "subject": msg.subject or "", "received_at": msg.received_at or "",
        "language": detect_from_text(msg.body_text or "").lang,
        "body_text": msg.body_text or "",
        "auto_submitted": bool(headers.get("Auto-Submitted", "").strip().lower() not in ("", "no")),
        "attachments": attachments or [],
        "fixture_id": fixture_id_for(msg.message_id_header),
        "intake": "imap",
    }


def _thread_root(msg: EmailMessage, headers: dict) -> str:
    """The thread id the router would write: first Message-ID in References, else this one."""
    refs = msg.references or headers.get("References", "")
    first = re.findall(r"<[^>]+>", refs or "")
    return first[0] if first else (msg.in_reply_to or headers.get("In-Reply-To", "")
                                   or msg.message_id_header or "")


def inbound_from_handoff(ho: handoff.Handoff) -> dict:
    e, mb = ho.email, ho.mailbox
    return {
        "dedup_key": ho.dedup_key,
        "mailbox": {"name": mb.get("name", ""), "address": mb.get("address", "")},
        "message_id_header": e.get("message_id_header", ""),
        "thread_id": e.get("thread_id", ""),
        "in_reply_to": e.get("in_reply_to", ""), "references": e.get("references", ""),
        "from_email": str(e.get("from_email", "")).lower(), "from_name": e.get("from_name", ""),
        "to": list(e.get("to") or []), "cc": list(e.get("cc") or []),
        "subject": e.get("subject", ""), "received_at": e.get("received_at", ""),
        "language": e.get("language", "en"), "body_text": e.get("body_text", ""),
        "auto_submitted": bool(e.get("auto_submitted")),
        "attachments": list(e.get("attachments") or []),
        "fixture_id": fixture_id_for(e.get("message_id_header", "")),
        "intake": "handoff", "handoff_id": ho.handoff_id,
    }


def fixture_id_for(message_id: str) -> str:
    """The Message-ID local part ('ota-01-...'): names the mock provider's answer file."""
    local = str(message_id or "").strip().strip("<>").partition("@")[0]
    return re.sub(r"[^A-Za-z0-9_-]+", "-", local)[:80]


def common_payload(inbound: dict) -> dict:
    """The part of an inbound that must be identical in both modes (used by the parity test)."""
    drop = {"intake", "handoff_id", "attachments"}
    return {k: v for k, v in inbound.items() if k not in drop}


# --------------------------------------------------------------------------
# gather
# --------------------------------------------------------------------------
def gather(settings: Settings, store: Any, *, now: Any = None, limit: int | None = None) -> Gathered:
    """Resolve the intake mode and collect this pass's emails (rejects are recorded)."""
    limit = int(limit or settings.agent_get("limit", 50))
    mode = handoff.resolve_intake(settings, now=now)
    out = Gathered(mode=mode)
    if mode == "handoff":
        for ho in handoff.claim_next(handoff.CODE, settings, limit=limit, now=now):
            inbound = inbound_from_handoff(ho)
            out.inbound.append(inbound)
            out.handoffs[inbound["dedup_key"]] = ho
        return out
    for box in mailbox_adapters(settings):
        messages = box.adapter.fetch_unread(limit=limit)
        keyed = [(m, handoff.dedup_key(m, box.address)) for m in messages]
        seen = store.already_processed("email", [k for _, k in keyed])
        for msg, key in keyed:
            if key in seen:
                continue
            reason = prefilter(msg, settings) or gate(msg.from_email, settings)
            if reason:
                out.inbound.append({**inbound_from_message(msg, box, key), "_reject": reason})
                continue
            if not handoff.claim_email(key, handoff.SLUG, handoff.make_handoff_id(key, 1),
                                       settings, now=now):
                continue
            prior = store.get_by_external("email", key)     # a waiting notice is seen again
            atts = ((prior.payload or {}).get("attachments", []) if prior is not None
                    else _save_attachments(settings, msg, key))
            out.inbound.append(inbound_from_message(msg, box, key, atts))
    return out


def _save_attachments(settings: Settings, msg: EmailMessage, key: str) -> list[dict]:
    if not msg.attachments:
        return []
    if settings.dry_run:
        return [a.to_dict() for a in msg.attachments]
    dest = sub_data_dir("attachments") / key
    return [a.to_dict() for a in save_attachments(msg.attachments, dest)]
