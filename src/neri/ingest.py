"""Parse and validate raw call records.

Only fields needed to *identify* a call are mandatory (call_id, borrower_id, turns).
Everything else is optional at ingest: a rule that needs a missing field returns
UNVERIFIABLE instead of the whole call being rejected (E4: fail closed, per invariant).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import Account, Call, Consent, Direction, Event, Speaker, Turn


class IngestError(ValueError):
    pass


_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
EVENT_TYPES = {"VERIFICATION_PASSED", "VERIFICATION_FAILED", "PARTY_CONFIRMED", "HANDOFF"}
PARTY_ROLES = {"BORROWER", "GUARANTOR", "THIRD_PARTY"}


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(raw: dict) -> str:
    return hashlib.sha256(canonical_json(raw).encode("utf-8")).hexdigest()


def _req(raw: dict, key: str, typ: type | tuple[type, ...]):
    if key not in raw:
        raise IngestError(f"missing required field '{key}'")
    val = raw[key]
    if not isinstance(val, typ) or isinstance(val, bool) and typ is not bool:
        raise IngestError(f"field '{key}' has wrong type")
    return val


def _opt_str(raw: dict, key: str) -> str | None:
    val = raw.get(key)
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise IngestError(f"field '{key}' must be a non-empty string")
    return val


SPEAKER_ALIASES = {
    "agent": Speaker.AGENT, "bot": Speaker.AGENT, "assistant": Speaker.AGENT, "ai": Speaker.AGENT,
    "voicebot": Speaker.AGENT, "system_agent": Speaker.AGENT,
    "borrower": Speaker.BORROWER, "customer": Speaker.BORROWER, "user": Speaker.BORROWER,
    "caller": Speaker.BORROWER, "callee": Speaker.BORROWER, "human": Speaker.BORROWER,
}


def _parse_turn(t: Any, idx: int, ids_given: bool) -> Turn:
    if not isinstance(t, dict):
        raise IngestError(f"turn[{idx}] is not an object")
    if ids_given:
        tid = _req(t, "turn_id", int)
        if tid != idx:
            raise IngestError(f"turn_id must be contiguous from 0 (expected {idx}, got {tid})")
    else:
        tid = idx  # no turn_id anywhere: list order is the turn order
    label = _req(t, "speaker", str).strip().lower()
    if label not in SPEAKER_ALIASES:
        raise IngestError(f"turn[{idx}] unknown speaker '{label}' (known: {sorted(SPEAKER_ALIASES)})")
    speaker = SPEAKER_ALIASES[label]
    text = _req(t, "text", str)
    conf = t.get("asr_conf", 1.0)
    if not _num(conf) or not 0.0 <= conf <= 1.0:
        raise IngestError(f"turn[{idx}] asr_conf must be in [0,1]")
    t_start = t.get("t_start", 0.0)
    t_end = t.get("t_end", t_start)
    if not all(_num(x) for x in (t_start, t_end)) or t_start < 0:
        raise IngestError(f"turn[{idx}] timestamps must be finite, non-negative numbers")
    if t_end < t_start:
        raise IngestError(f"turn[{idx}] t_end < t_start")
    lang = t.get("lang")
    if lang is not None and not isinstance(lang, str):
        raise IngestError(f"turn[{idx}] lang must be a string")
    return Turn(tid, speaker, float(t_start), float(t_end), text, float(conf), lang)


def parse_call(raw: Any) -> Call:
    if not isinstance(raw, dict):
        raise IngestError("record is not an object")
    call_id = _req(raw, "call_id", str)
    if not call_id.strip():
        raise IngestError("call_id is empty")
    borrower_id = _req(raw, "borrower_id", str)
    turns_raw = _req(raw, "turns", list)
    with_id = [isinstance(t, dict) and "turn_id" in t for t in turns_raw]
    if any(with_id) and not all(with_id):
        raise IngestError("turn_id must be given on every turn or on none")
    turns = tuple(_parse_turn(t, i, all(with_id) and bool(with_id)) for i, t in enumerate(turns_raw))

    try:
        direction = Direction(raw.get("direction", "OUTBOUND"))
    except ValueError as e:
        raise IngestError("unknown direction") from e

    call_start = None
    if raw.get("call_start") is not None:
        try:
            call_start = datetime.fromisoformat(raw["call_start"])
        except (TypeError, ValueError) as e:
            raise IngestError("call_start is not ISO-8601") from e
        if call_start.tzinfo is None:
            raise IngestError("call_start must carry a UTC offset")

    tz = _opt_str(raw, "borrower_tz")
    if tz is not None:
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise IngestError(f"unknown borrower_tz '{tz}'") from e

    account = None
    if raw.get("account") is not None:
        a = raw["account"]
        if not isinstance(a, dict):
            raise IngestError("account must be an object")
        amt = a.get("amount_due")
        if not _num(amt) or amt < 0:
            raise IngestError("account.amount_due must be a non-negative number")
        known = a.get("known_amounts", {}) or {}
        if not isinstance(known, dict) or any(
                not _num(v) or v < 0 for v in known.values()):
            raise IngestError("account.known_amounts must map labels to non-negative numbers")
        in_default = a.get("in_default")
        if in_default is not None and not isinstance(in_default, bool):
            raise IngestError("account.in_default must be true, false or absent")
        account = Account(float(amt), str(a.get("currency", "INR")), str(a.get("masked_account", "")),
                          tuple(sorted(float(v) for v in known.values())), in_default)

    consents = []
    for c in raw.get("consents", []) or []:
        if not isinstance(c, dict) or "from" not in c or "to" not in c:
            raise IngestError("consent needs 'from' and 'to'")
        if not all(isinstance(c[k], str) and _HHMM.match(c[k]) for k in ("from", "to")):
            raise IngestError("consent 'from'/'to' must be HH:MM (24h)")
        consents.append(Consent(str(c.get("type", "CONTACT_WINDOW")), str(c["from"]), str(c["to"])))

    events = []
    for e in raw.get("events", []) or []:
        if not isinstance(e, dict):
            raise IngestError("event is not an object")
        etype = _req(e, "type", str)
        if etype not in EVENT_TYPES:
            raise IngestError(f"unknown event type '{etype}' (known: {sorted(EVENT_TYPES)})")
        if etype == "PARTY_CONFIRMED" and str(e.get("role", "")).upper() not in PARTY_ROLES:
            raise IngestError(f"PARTY_CONFIRMED needs role in {sorted(PARTY_ROLES)}")
        tid = _req(e, "turn_id", int)
        if not 0 <= tid < len(turns):
            raise IngestError(f"event {etype} references unknown turn {tid}")
        events.append(Event(etype, tid, e.get("role")))

    return Call(
        call_id=call_id,
        lender_id=str(raw.get("lender_id", "")),
        lender_name=str(raw.get("lender_name", "")),
        lender_type=str(raw.get("lender_type", "")),
        borrower_id=borrower_id,
        direction=direction,
        call_start=call_start,  # type: ignore[arg-type]
        borrower_tz=tz,  # type: ignore[arg-type]
        account=account,  # type: ignore[arg-type]
        consents=tuple(consents),
        events=tuple(sorted(events, key=lambda ev: (ev.turn_id, ev.type))),
        events_present="events" in raw and raw["events"] is not None,
        turns=turns,
        content_hash=content_hash(raw),
    )
