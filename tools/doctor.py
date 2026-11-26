#!/usr/bin/env python3
"""tools/doctor.py - is Inbox OTA AI configured and reachable right now?

    make doctor
    python3 tools/doctor.py

Runs the generic core checks (python, deps, config, .env, hotel identity, mode, llm
provider, every adapter, the store, knowledge) plus this agent's own: the OTA
patterns compile, the prompts exist, each mailbox answers, the handoff folder is
usable and the PMS export is fresh. Exits 0 when everything passed, 1 when a FAIL
line needs fixing. Never a traceback.
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (REPO_ROOT, REPO_ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from core.config import ConfigError, Settings, load_settings  # noqa: E402
from core.doctor import FAIL, PASS, WARN, Check, print_table, run_checks  # noqa: E402

import engine  # noqa: E402
import handoff  # noqa: E402
import intake  # noqa: E402


def check_ota_config(settings: Settings) -> Check:
    try:
        engine.validate_agent_config(settings)
    except ConfigError as exc:
        return Check("ota config", FAIL, str(exc), "Compare config/agent.yaml with config/agent.example.yaml.")
    bad = []
    for ota, spec in (settings.agent_get("ota.patterns", {}) or {}).items():
        regexes = [x for lst in (spec.get("subject") or {}).values() for x in lst]
        regexes += [x for lst in (spec.get("fields") or {}).values() for x in lst]
        for rx in regexes:
            try:
                re.compile(rx)
            except re.error as exc:
                bad.append(f"{ota}: {rx!r} ({exc})")
    if bad:
        return Check("ota patterns", FAIL, f"{len(bad)} bad regex: {bad[0]}",
                     "Fix the pattern in config/agent.yaml under ota.patterns.")
    allowed = list(settings.agent_get("ota.sender_domains", []) or [])
    stray = [d for ds in (settings.agent_get("ota.sources", {}) or {}).values() for d in ds
             if d not in allowed]
    if stray:
        return Check("ota config", WARN, f"in ota.sources but not ota.sender_domains: {', '.join(stray)}",
                     "Add them to ota.sender_domains or the agent will skip mail from them.")
    return Check("ota config", PASS, f"{len(allowed)} sender domains, "
                 f"{len(settings.agent_get('ota.sources', {}))} OTAs, patterns compile")


def check_prompts(settings: Settings) -> Check:
    need = ["prompts/classify_notice.md", "prompts/extract.md",
            "prompts/schemas/classify_notice.json", "prompts/schemas/extract.json"]
    missing = [p for p in need if not (REPO_ROOT / p).is_file()]
    if missing:
        return Check("prompts", FAIL, f"missing {', '.join(missing)}", "Restore them from git.")
    return Check("prompts", PASS, "classify_notice + extract and their schemas present")


def check_mailboxes(settings: Settings) -> list[Check]:
    out = []
    for box in intake.mailbox_adapters(settings):
        health = box.adapter.ping()
        out.append(Check(f"mailbox {box.name}", PASS if health.ok else FAIL,
                         f"{box.address or '?'}: {health.detail}", health.fix_hint))
    return out


def check_handoff(settings: Settings) -> Check:
    mode = str(settings.agent_get("intake.mode", "auto"))
    shown = handoff.handoff_dir_setting(settings)
    ready = handoff.folder_ready(settings)
    if mode == "handoff" and not handoff.root_dir(settings).is_dir():
        return Check("handoff folder", FAIL,
                     f"handoff folder {shown} not found: run inbox-router-ai setup or set intake.mode: imap",
                     "Or create it here with: python3 tools/handoff.py init")
    if not ready:
        return Check("handoff folder", PASS, f"none at {shown}: this agent works standalone (intake: imap)")
    age = handoff._router_age_minutes(settings, datetime.now(timezone.utc))
    seen = "router not seen yet" if age is None else f"router seen {age:.0f} min ago"
    return Check("handoff folder", PASS, f"{shown} ready, {seen}, intake.mode: {mode}")


def check_pms_export(settings: Settings) -> Check:
    if settings.systems.pms.adapter != "csv":
        return Check("pms export", PASS, f"pms adapter is {settings.systems.pms.adapter}: live read, no export age")
    ctx = engine.Context(settings, None)  # type: ignore[arg-type]
    path = ctx._csv_file()
    if path is None or not path.exists():
        return Check("pms export", FAIL, f"{path} not found",
                     "Export reservations from your PMS to that file (docs/integrations.md).")
    age = ctx.export_age_hours() or 0
    limit = float(settings.agent_get("ota.max_export_age_hours", 6))
    if age > limit:
        return Check("pms export", WARN, f"{path.name} is {age:.0f} h old (limit {limit:g} h): matches are held as waiting",
                     "Refresh the export, or schedule the export job (docs/integrations.md).")
    return Check("pms export", PASS, f"{path.name} is {age:.1f} h old")


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        checks = run_checks(None) + [Check("config", FAIL, str(exc), "Fix config/hotel.yaml or config/agent.yaml.")]
        return print_table(checks, title="Inbox OTA AI - doctor")
    checks = run_checks(settings, extra=[check_ota_config, check_prompts, check_mailboxes,
                                         check_handoff, check_pms_export])
    return print_table(checks, title="Inbox OTA AI - doctor")


if __name__ == "__main__":
    raise SystemExit(main())
