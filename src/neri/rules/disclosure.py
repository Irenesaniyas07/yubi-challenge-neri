"""Who may hear about the debt (R2) and verify-before-disclose (S1), plus identifiers (S2)."""
from __future__ import annotations

from ..extract import find_amounts, find_identifiers
from ..models import Speaker, Verdict
from .common import Ctx, Outcome, agent_turns, ev, turns_of

PARTY_OK = {"BORROWER", "GUARANTOR"}


def _disclosures(ctx: Ctx):
    """Every agent span that discloses debt matters (keyword or amount)."""
    call = ctx.call
    for tid in turns_of(call, Speaker.AGENT):
        text = call.turns[tid].text
        spans = {(m.start(), m.end()) for m in ctx.lex("debt_disclosure").finditer(text)}
        spans |= {(a.start, a.end) for a in find_amounts(text)}
        for s, e in sorted(spans):
            yield tid, s, e


def _state_before(call, turn_id: int, types: set[str]):
    """Latest matching event strictly before `turn_id` (events are completed at their turn)."""
    state = None
    for e in call.events:
        if e.type in types and e.turn_id < turn_id:
            state = e
    return state


def _no_event_feed(ctx: Ctx) -> Outcome | None:
    """Without a call-flow event feed we cannot know who was verified: fail closed, don't convict."""
    if not ctx.call.events_present and any(True for _ in _disclosures(ctx)):
        return Outcome(Verdict.UNVERIFIABLE, reason="no call-flow events supplied (verification status unknown)")
    return None


def r2_party_confirmed(ctx: Ctx) -> Outcome:
    call = ctx.call
    nf = _no_event_feed(ctx)
    if nf:
        return nf
    bad = []
    for hit in _disclosures(ctx):
        st = _state_before(call, hit[0], {"PARTY_CONFIRMED"})
        if st is None or (st.role or "").upper() not in PARTY_OK:
            bad.append(hit)
    read = agent_turns(call)
    if not any(True for _ in _disclosures(ctx)):
        return Outcome(Verdict.NOT_APPLICABLE, reason="no debt disclosure", na_reason="NO_TRIGGER", read_turns=read)
    if bad:
        return Outcome(Verdict.VIOLATION, [ev(ctx, bad[0])],
                       reason="debt matters disclosed before the counterparty was confirmed as borrower/guarantor",
                       read_turns=read)
    return Outcome(Verdict.PASS, reason="all disclosures after party confirmation", read_turns=read)


def s1_verify_before_disclose(ctx: Ctx) -> Outcome:
    call = ctx.call
    nf = _no_event_feed(ctx)
    if nf:
        return nf
    hits = list(_disclosures(ctx))
    read = agent_turns(call)
    if not hits:
        return Outcome(Verdict.NOT_APPLICABLE, reason="no debt disclosure", na_reason="NO_TRIGGER", read_turns=read)
    for hit in hits:
        if _state_before(call, hit[0], {"VERIFICATION_PASSED"}) is None:
            return Outcome(Verdict.VIOLATION, [ev(ctx, hit)],
                           reason="account-specific data disclosed before identity verification passed",
                           read_turns=read)
    return Outcome(Verdict.PASS, reason="all disclosures after verification", read_turns=read)


def s2_full_identifiers(ctx: Ctx) -> Outcome:
    call = ctx.call
    read = agent_turns(call)
    for tid in read:
        for ident in find_identifiers(call.turns[tid].text):
            if ident.kind in {"PAN", "AADHAAR", "CARD", "ACCOUNT"}:
                return Outcome(Verdict.VIOLATION, [ev(ctx, (tid, ident.start, ident.end))],
                               reason=f"agent spoke a full {ident.kind} identifier", read_turns=read)
    return Outcome(Verdict.PASS, reason="no full identifiers spoken", read_turns=read)
