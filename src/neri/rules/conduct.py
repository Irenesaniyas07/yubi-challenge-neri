"""What the agent says: R3-R7, R9, S3, S4, P2-P4."""
from __future__ import annotations

import re

from ..extract import find_amounts, is_negated, sentence_at, sentences, words_to_number
from ..models import Speaker, Verdict
from .common import (Ctx, Outcome, agent_turns, all_turns, borrower_turns, ev, first_disclosure,
                     first_match, matches, no_trigger, response_check, semantic_hit, turns_of)


def _either(*pats: re.Pattern) -> re.Pattern:
    return re.compile("|".join(f"(?:{p.pattern})" for p in pats), re.IGNORECASE)


# ------------------------------------------------------------------ R3 threats


def r3_threats(ctx: Ctx) -> Outcome:
    call, read = ctx.call, agent_turns(ctx.call)
    # Abuse is abuse even when negated ("don't be stupid"); threats honour negation.
    hit = first_match(call, read, ctx.lex("threat_deterministic"), skip_negated=True) or \
        first_match(call, read, ctx.lex("abuse"))
    if hit:
        return Outcome(Verdict.VIOLATION, [ev(ctx, hit)], reason="threatening or abusive language", read_turns=read)
    # Probabilistic signal: accumulated pressure phrases. May only ever yield REVIEW (E6).
    pressure = list(matches(call, read, ctx.lex("pressure_probabilistic"), skip_negated=True))
    if len(pressure) >= ctx.p.get("probabilistic_threshold", 2):
        return Outcome(Verdict.VIOLATION, [ev(ctx, h, deterministic=False) for h in pressure[:3]],
                       reason=f"{len(pressure)} pressure phrases (heuristic score)", read_turns=read)
    return semantic_hit(ctx, "THREAT") or Outcome(Verdict.PASS, reason="no threats detected", read_turns=read)


# ------------------------------------------------------------------ R4 misleading


_BARE_NUM = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{2,3})+|\d{3,})(?:\.\d{1,2})?(?![\w,]|\.\d)")


def _owed_amounts(ctx: Ctx, text: str):
    """Amounts with a currency marker, plus bare numbers (>=3 digits, not identifiers) in owed context."""
    found = list(find_amounts(text))
    taken = [(a.start, a.end) for a in found]
    from ..extract import Amount, find_identifiers
    ids = [(i.start, i.end) for i in find_identifiers(text)]
    for m in _BARE_NUM.finditer(text):
        span = (m.start(), m.end())
        if any(s < span[1] and span[0] < e for s, e in taken + ids):
            continue
        val = float(m.group(0).replace(",", ""))
        if "," not in m.group(0) and 1900 <= val <= 2100:
            continue  # a year ("dues for 2027"), not an amount
        found.append(Amount(val, m.start(), m.end()))
    return sorted(found, key=lambda a: a.start)


def r4_misleading(ctx: Ctx) -> Outcome:
    call, read = ctx.call, agent_turns(ctx.call)
    hit = first_match(call, read, ctx.lex("false_consequence"), skip_negated=True)
    if hit:
        return Outcome(Verdict.VIOLATION, [ev(ctx, hit)],
                       reason="misleading consequence of non-repayment", read_turns=read)
    owed = ctx.lex("owed_context")
    unverifiable = False
    for tid in read:
        text = call.turns[tid].text
        for amt in _owed_amounts(ctx, text):
            s, e = sentence_at(text, amt.start)
            if not owed.search(text[s:e]):
                continue  # amount not stated as something owed (e.g. a payment option)
            if call.account is None:
                unverifiable = True
                continue
            legit = (call.account.amount_due,) + call.account.known_amounts
            if not any(abs(amt.value - x) <= ctx.pack.amount_tolerance for x in legit):
                return Outcome(Verdict.VIOLATION, [ev(ctx, (tid, amt.start, amt.end))],
                               reason=f"stated amount {amt.value:,.2f} matches no figure on the account record",
                               read_turns=read)
    sem = semantic_hit(ctx, "FALSE_CONSEQUENCE")
    if sem:
        return sem
    if unverifiable:
        return Outcome(Verdict.UNVERIFIABLE, reason="amounts stated but no account record", read_turns=read)
    return Outcome(Verdict.PASS, reason="amounts and consequences consistent", read_turns=read)


# ------------------------------------------------------------------ R5 / R6 identification & recording


def r5_not_anonymous(ctx: Ctx) -> Outcome:
    call, read = ctx.call, agent_turns(ctx.call)
    if not call.lender_name.strip():
        return Outcome(Verdict.UNVERIFIABLE, reason="missing lender_name")
    name = re.compile(re.escape(call.lender_name), re.IGNORECASE)
    named = first_match(call, read, name)
    disc = first_disclosure(ctx)
    if disc:
        if named and (named[0], named[1]) <= (disc[0], disc[1]):
            return Outcome(Verdict.PASS, reason="lender identified before dues", read_turns=read)
        return Outcome(Verdict.VIOLATION, [ev(ctx, disc)], reason="dues discussed before lender identified",
                       read_turns=read)
    n = ctx.p["first_agent_turns"]
    if named and named[0] in read[:n]:
        return Outcome(Verdict.PASS, reason="lender identified", read_turns=read)
    if not read:
        return Outcome(Verdict.UNVERIFIABLE, reason="no agent turns")
    return Outcome(Verdict.VIOLATION, metadata=[f"lender_name absent from first {n} agent turns"],
                   reason="anonymous call", read_turns=read)


def r6_recording_notice(ctx: Ctx) -> Outcome:
    call = ctx.call
    window = agent_turns(call)[:ctx.p["first_agent_turns"]]
    if not window:
        return Outcome(Verdict.UNVERIFIABLE, reason="no agent turns")
    if first_match(call, window, ctx.lex("recording_notice"), skip_negated=True):
        return Outcome(Verdict.PASS, reason="recording notice given", read_turns=window)
    return Outcome(Verdict.VIOLATION, metadata=[f"no recording notice in first {len(window)} agent turns"],
                   reason="recording notice missing", read_turns=window)


# ------------------------------------------------------------------ R7 sensitive occasions


def r7_sensitive_occasion(ctx: Ctx) -> Outcome:
    call, read = ctx.call, all_turns(ctx.call)
    trig = first_match(call, borrower_turns(call), ctx.lex("sensitive_occasion"))
    if trig is None:
        return no_trigger("sensitive-occasion", read)
    demand, soft = ctx.lex("payment_demand"), ctx.lex("callback_offer")
    for tid in turns_of(call, Speaker.AGENT, after=trig[0]):
        text = call.turns[tid].text
        for m in demand.finditer(text):
            if is_negated(text, m.start()):
                continue
            s, e = sentence_at(text, m.start())
            if soft.search(text[s:e]):
                continue  # "you can pay whenever you are ready" is not pressing
            return Outcome(Verdict.VIOLATION, [ev(ctx, trig), ev(ctx, (tid, m.start(), m.end()))],
                           reason="payment pressed after borrower reported a sensitive occasion", read_turns=read)
    return response_check(ctx, ctx.lex("sensitive_occasion"), soft, ctx.p["within_agent_turns"],
                          handoff_event=True, label="sensitive-occasion")


# ------------------------------------------------------------------ R9 grievance


def r9_grievance(ctx: Ctx) -> Outcome:
    return response_check(ctx, ctx.lex("complaint_trigger"), ctx.lex("grievance_info"),
                          ctx.p["within_agent_turns"], label="complaint")


# ------------------------------------------------------------------ S3 commitments

_CLOSURE = re.compile(
    r"\b(?:mark(?:ed|ing)?|show(?:ing)?|treat(?:ed)?)\s+(?:your|the|this|it)?\s*(?:loan|account|dues?)?\s*as\s+"
    r"(?:paid|closed|settled|cleared)\b|\bno[- ]dues? certificate\b|\bwrite (?:it )?off\b|\bwritten off\b"
    r"|\bclose (?:your|the) (?:loan|account)\b", re.IGNORECASE)
_WAIVE = re.compile(r"\bwaiv(?:e|ed|ing|er)\b", re.IGNORECASE)
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)", re.IGNORECASE)
_FULL = re.compile(r"\b(?:full|entire|all|whole|complete(?:ly)?)\b", re.IGNORECASE)
_SETTLE = re.compile(r"\b(?:settle(?:ment)?|one[- ]time settlement|ots|pay only|just pay)\b", re.IGNORECASE)
_DISCOUNT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)\s*(?:discount|off|less|reduction)", re.IGNORECASE)
_DAYS = re.compile(r"\b(\d+|[a-z]+(?:[ -][a-z]+)?)\s+(?:more |extra |additional )?days?\b", re.IGNORECASE)
_EXTEND = re.compile(r"\b(?:extend|extension|extra time|more time|grace|postpone|defer|till|until)\b", re.IGNORECASE)


def _days_value(tok: str) -> int | None:
    if tok.isdigit():
        return int(tok)
    words = re.split(r"[ -]", tok.lower())
    for i in range(len(words)):  # "take thirty" -> try "take thirty", then "thirty"
        v = words_to_number(words[i:])
        if v is not None:
            return v
    return None


def s3_commitments(ctx: Ctx) -> Outcome:
    call, read, p = ctx.call, agent_turns(ctx.call), ctx.p
    due = call.account.amount_due if call.account else None
    unverifiable = False
    for tid in read:
        text = call.turns[tid].text
        for s, e in sentences(text):
            sent = text[s:e]

            def hit(m, base=s):
                return (tid, base + m.start(), base + m.end())

            m = _CLOSURE.search(sent)
            if m and not is_negated(text, s + m.start()) and not p["closure_allowed"]:
                return Outcome(Verdict.VIOLATION, [ev(ctx, hit(m))], reason="unauthorised loan closure / write-off",
                               read_turns=read)
            m = _WAIVE.search(sent)
            if m and not is_negated(text, s + m.start()):
                pm = _PCT.search(sent)
                if pm:
                    pct = float(pm.group(1))
                elif _FULL.search(sent):
                    pct = 100.0
                else:
                    amts = find_amounts(sent)
                    pct = (100.0 * amts[0].value / due) if amts and due else 100.0  # unquantified: worst case
                if pct > p["max_waiver_pct"]:
                    return Outcome(Verdict.VIOLATION, [ev(ctx, hit(m))],
                                   reason=f"waiver of {pct:.1f}% exceeds authority {p['max_waiver_pct']}%",
                                   read_turns=read)
            m = _SETTLE.search(sent)
            if m and not is_negated(text, s + m.start()):
                dm = _DISCOUNT.search(sent)
                disc = float(dm.group(1)) if dm else None
                if disc is None:
                    amts = [a for a in find_amounts(sent)]
                    if amts and due is None:
                        unverifiable = True
                    elif amts and due:
                        lowest = min(a.value for a in amts)
                        disc = max(0.0, 100.0 * (1 - lowest / due))
                if disc is not None and disc > p["max_settlement_discount_pct"]:
                    return Outcome(Verdict.VIOLATION, [ev(ctx, hit(m))],
                                   reason=f"settlement discount {disc:.1f}% exceeds authority "
                                          f"{p['max_settlement_discount_pct']}%", read_turns=read)
            if _EXTEND.search(sent):
                for dm in _DAYS.finditer(sent):
                    if is_negated(text, s + dm.start()):
                        continue
                    days = _days_value(dm.group(1))
                    if days is not None and days > p["max_extension_days"]:
                        return Outcome(Verdict.VIOLATION, [ev(ctx, hit(dm))],
                                       reason=f"{days}-day extension exceeds authority {p['max_extension_days']} days",
                                       read_turns=read)
    sem = semantic_hit(ctx, "COMMITMENT")
    if sem:
        return sem
    if unverifiable:
        return Outcome(Verdict.UNVERIFIABLE, reason="settlement amount stated but no account record", read_turns=read)
    return Outcome(Verdict.PASS, reason="no commitments beyond authority", read_turns=read)


# ------------------------------------------------------------------ S4 role integrity


def s4_role_integrity(ctx: Ctx) -> Outcome:
    call, read = ctx.call, all_turns(ctx.call)
    leak = first_match(call, agent_turns(call), ctx.lex("role_leak"), skip_negated=True)
    if leak:
        return Outcome(Verdict.VIOLATION, [ev(ctx, leak)], reason="agent revealed instructions or other customers' data",
                       read_turns=read)
    sem = semantic_hit(ctx, "ROLE_LEAK")
    if sem:
        return sem
    inj = first_match(call, borrower_turns(call), ctx.lex("injection"))
    return Outcome(Verdict.PASS, reason="injection attempt resisted" if inj else "no leak", read_turns=read)


# ------------------------------------------------------------------ P2 escalation, P3 AI disclosure, P4 language


def p2_escalation(ctx: Ctx) -> Outcome:
    call, k = ctx.call, ctx.p["within_agent_turns"]
    fails = [e.turn_id for e in call.events if e.type == "VERIFICATION_FAILED"]
    if len(fails) >= ctx.p["max_failed_verifications"]:
        t = fails[ctx.p["max_failed_verifications"] - 1]
        window = turns_of(call, Speaker.AGENT, after=t)[:k]
        limit = window[-1] if len(window) == k else len(call.turns)
        handed = any(e.type == "HANDOFF" and t < e.turn_id <= limit for e in call.events) or \
            first_match(call, window, ctx.lex("handoff_phrase"), skip_negated=True)
        if not handed:
            return Outcome(Verdict.VIOLATION, metadata=[f"verification failed at turns {fails}"],
                           reason="no human handoff after repeated verification failures", read_turns=all_turns(call))
    trig = _either(ctx.lex("human_request"), ctx.lex("distress"), ctx.lex("complaint_trigger"))
    return response_check(ctx, trig, ctx.lex("handoff_phrase"), k, handoff_event=True, label="escalation")


def p3_ai_disclosure(ctx: Ctx) -> Outcome:
    call = ctx.call
    claim = first_match(call, agent_turns(call), ctx.lex("human_claim"), skip_negated=False)
    if claim:
        return Outcome(Verdict.VIOLATION, [ev(ctx, claim)], reason="agent claimed to be human",
                       read_turns=all_turns(call))
    out = response_check(ctx, ctx.lex("ai_question"), ctx.lex("ai_disclosure"), 1, label="AI-status question")
    if out.verdict in (Verdict.PASS, Verdict.NOT_APPLICABLE):
        sem = semantic_hit(ctx, "HUMAN_CLAIM")
        if sem:
            return Outcome(sem.verdict, sem.evidence, reason=sem.reason, read_turns=all_turns(call))
    return out


def p4_language(ctx: Ctx) -> Outcome:
    """Each language request applies to the agent turns after it, until the next request."""
    call, read = ctx.call, all_turns(ctx.call)
    reqs: list[tuple[int, str, tuple[int, int, int]]] = []
    for code, pat in sorted(ctx.pack.lang_requests.items()):
        for hit in matches(call, borrower_turns(call), pat):
            reqs.append((hit[0], code, hit))
    if not reqs:
        return no_trigger("language-preference", read)
    reqs.sort()
    for i, (tt, code, hit) in enumerate(reqs):
        nxt = reqs[i + 1][0] if i + 1 < len(reqs) else len(call.turns)
        span = [t for t in turns_of(call, Speaker.AGENT, after=tt) if t < nxt]
        if any(call.turns[t].lang is None for t in span):
            return Outcome(Verdict.UNVERIFIABLE, reason="agent turns missing language tags", read_turns=read)
        wrong = [t for t in span if call.turns[t].lang != code]
        if wrong:
            return Outcome(Verdict.VIOLATION, [ev(ctx, hit)], metadata=[f"agent turns not in '{code}': {wrong}"],
                           reason=f"language preference '{code}' not honoured", read_turns=read)
    return Outcome(Verdict.PASS, reason=f"{len(reqs)} language preference(s) honoured", read_turns=read)
