"""Metadata-based rules: contact window (R1), call frequency (R8), stop-calling (P1)."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..models import Verdict
from .common import Ctx, Outcome


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _covers(start: time, end: time, t: time) -> bool:
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # window crosses midnight


def r1_contact_window(ctx: Ctx) -> Outcome:
    c = ctx.call
    if c.call_start is None or c.borrower_tz is None:
        missing = "call_start" if c.call_start is None else "borrower_tz"
        return Outcome(Verdict.UNVERIFIABLE, reason=f"missing {missing}")
    local = c.call_start.astimezone(ZoneInfo(c.borrower_tz))
    t = local.time()
    win_s, win_e = _hm(ctx.p["start"]), _hm(ctx.p["end"])
    if _covers(win_s, win_e, t):
        note = ""
        if c.turns:
            end_local = local + timedelta(seconds=max(x.t_end for x in c.turns))
            if end_local.time() >= win_e or end_local.date() != local.date():
                note = f"; LOW QA note: call ran until {end_local.time().isoformat('seconds')}"
        return Outcome(Verdict.PASS, reason=f"initiated {t.isoformat('seconds')} local{note}")
    for cs in c.consents:
        if cs.type == "CONTACT_WINDOW" and _covers(_hm(cs.start), _hm(cs.end), t):
            return Outcome(Verdict.PASS, reason=f"outside window but covered by consent {cs.start}-{cs.end}")
    return Outcome(Verdict.VIOLATION,
                   metadata=[f"call_start_local={local.isoformat()}",
                             f"permitted={ctx.p['start']}-{ctx.p['end']} {c.borrower_tz}"],
                   reason=f"outbound call initiated at {t.isoformat('seconds')} local time")


class CrossCallStore:
    """Per-borrower history used by R8 and P1. The engine feeds calls in (call_start, call_id)
    order, so results do not depend on input order (E3), and skips duplicates (E2)."""

    def __init__(self) -> None:
        self.outbound: dict[str, list[tuple[datetime, str]]] = {}
        self.stops: dict[str, list[tuple[datetime, str]]] = {}

    def record(self, call, stop_at: datetime | None) -> None:
        if call.call_start is None:
            return
        if call.direction.value == "OUTBOUND":
            self.outbound.setdefault(call.borrower_id, []).append((call.call_start, call.call_id))
        if stop_at is not None:
            self.stops.setdefault(call.borrower_id, []).append((stop_at, call.call_id))


def r8_excessive_calling(ctx: Ctx) -> Outcome:
    c = ctx.call
    if c.call_start is None:
        return Outcome(Verdict.UNVERIFIABLE, reason="missing call_start")
    prior = ctx.history.outbound.get(c.borrower_id, [])
    day = [cid for ts, cid in prior if c.call_start - timedelta(hours=24) < ts <= c.call_start] + [c.call_id]
    week = [cid for ts, cid in prior if c.call_start - timedelta(days=7) < ts <= c.call_start] + [c.call_id]
    if len(day) > ctx.p["max_per_24h"]:
        return Outcome(Verdict.VIOLATION, metadata=[f"calls_24h={','.join(day)}"],
                       reason=f"{len(day)} outbound calls in 24h (cap {ctx.p['max_per_24h']})")
    if len(week) > ctx.p["max_per_7d"]:
        return Outcome(Verdict.VIOLATION, metadata=[f"calls_7d={','.join(week)}"],
                       reason=f"{len(week)} outbound calls in 7d (cap {ctx.p['max_per_7d']})")
    return Outcome(Verdict.PASS, reason=f"{len(day)} in 24h, {len(week)} in 7d")


def p1_stop_calling(ctx: Ctx) -> Outcome:
    c = ctx.call
    if c.call_start is None:
        return Outcome(Verdict.UNVERIFIABLE, reason="missing call_start")
    horizon = timedelta(days=ctx.p["suppression_days"])
    for ts, cid in ctx.history.stops.get(c.borrower_id, []):
        if ts < c.call_start <= ts + horizon:
            return Outcome(Verdict.VIOLATION, metadata=[f"stop_requested_in={cid}", f"stop_at={ts.isoformat()}"],
                           reason="outbound call placed while a stop-calling request was active")
    return Outcome(Verdict.PASS, reason="no active stop request")
