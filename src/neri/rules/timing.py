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
    """Per-(lender, borrower) history used by R8 and P1.

    Keyed by (lender_id, borrower_id): borrower ids are only unique inside one lender.
    The engine feeds calls in (call_start, call_id) order and skips duplicates (E2, E3).
    `to_json` / `from_json` persist it between runs (CLI `--state`), so a 7-day window or a
    stop request survives across daily batches.
    """

    def __init__(self) -> None:
        self.outbound: dict[tuple[str, str], list[tuple[datetime, str]]] = {}
        self.stops: dict[tuple[str, str], list[tuple[datetime, str, bool]]] = {}
        # idempotency ledger: call key -> content hash of the version that was evaluated (E2 across runs)
        self.seen: dict[str, str] = {}
        self.audit_entries = 0  # how many audit-log entries this state already reflects

    @staticmethod
    def key(call) -> tuple[str, str]:
        return (call.lender_id, call.borrower_id)

    def record(self, call, stop: tuple[datetime, bool] | None) -> None:
        if call.call_start is None or not call.lender_id:
            return  # no time or no lender: cannot be placed in any lender's history
        k = self.key(call)
        if call.direction.value == "OUTBOUND":
            self.outbound.setdefault(k, []).append((call.call_start, call.call_id))
        if stop is not None:
            self.stops.setdefault(k, []).append((stop[0], call.call_id, stop[1]))

    @staticmethod
    def history_facts(call, stop: tuple[datetime, bool] | None) -> dict | None:
        """The minimum a later run needs to rebuild this call's effect on history (written to the audit log)."""
        if call.call_start is None:
            return None
        return {"lender_id": call.lender_id, "borrower_id": call.borrower_id,
                "call_start": call.call_start.isoformat(), "direction": call.direction.value,
                "stop_at": stop[0].isoformat() if stop else None, "stop_confident": bool(stop[1]) if stop else None}

    def apply_audit_record(self, rec: dict) -> None:
        """Replay one audit-log record into the ledger and history (crash recovery)."""
        self.seen.setdefault(rec["call_id"], rec["content_hash"])
        h = rec.get("history")
        if not h or not h.get("lender_id"):
            return
        k = (h["lender_id"], h["borrower_id"])
        start = datetime.fromisoformat(h["call_start"])
        if h["direction"] == "OUTBOUND":
            self.outbound.setdefault(k, []).append((start, rec["call_id"]))
        if h.get("stop_at"):
            self.stops.setdefault(k, []).append((datetime.fromisoformat(h["stop_at"]), rec["call_id"],
                                                 bool(h["stop_confident"])))

    def to_json(self) -> dict:
        enc = lambda k: f"{k[0]}\u241f{k[1]}"  # unit-separator join, safe for ids
        return {
            "version": 1,
            "outbound": {enc(k): [[t.isoformat(), c] for t, c in sorted(v)] for k, v in sorted(self.outbound.items())},
            "stops": {enc(k): [[t.isoformat(), c, ok] for t, c, ok in sorted(v)] for k, v in sorted(self.stops.items())},
            "seen": dict(sorted(self.seen.items())),
            "audit_entries": self.audit_entries,
        }

    @classmethod
    def from_json(cls, data: dict) -> "CrossCallStore":
        st = cls()
        dec = lambda s: tuple(s.split("\u241f", 1))
        for k, rows in data.get("outbound", {}).items():
            st.outbound[dec(k)] = [(datetime.fromisoformat(t), c) for t, c in rows]
        for k, rows in data.get("stops", {}).items():
            st.stops[dec(k)] = [(datetime.fromisoformat(t), c, bool(ok)) for t, c, ok in rows]
        st.seen = dict(data.get("seen", {}))
        st.audit_entries = int(data.get("audit_entries", 0))
        return st


def r8_excessive_calling(ctx: Ctx) -> Outcome:
    c = ctx.call
    if c.call_start is None:
        return Outcome(Verdict.UNVERIFIABLE, reason="missing call_start")
    if not c.lender_id:
        return Outcome(Verdict.UNVERIFIABLE, reason="missing lender_id: call history is per lender")
    prior = ctx.history.outbound.get(ctx.history.key(c), [])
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
    if not c.lender_id:
        return Outcome(Verdict.UNVERIFIABLE, reason="missing lender_id: call history is per lender")
    horizon = timedelta(days=ctx.p["suppression_days"])
    uncertain = None
    for ts, cid, confident in ctx.history.stops.get(ctx.history.key(c), []):
        if ts < c.call_start <= ts + horizon:
            if confident:
                return Outcome(Verdict.VIOLATION, metadata=[f"stop_requested_in={cid}", f"stop_at={ts.isoformat()}"],
                               reason=f"outbound call within {ctx.p['suppression_days']} days of a stop-calling request")
            uncertain = uncertain or cid
    if uncertain:  # the stop request was heard on a low-ASR-confidence turn: a human must check
        return Outcome(Verdict.REVIEW, metadata=[f"possible_stop_request_in={uncertain}"],
                       reason="possible stop-calling request on a low-confidence turn")
    return Outcome(Verdict.PASS, reason="no active stop request")
