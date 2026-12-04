"""Shared helpers and the rule interface."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable

from ..evidence import make_evidence
from ..extract import find_amounts, is_negated, sentences
from ..models import Call, Evidence, Speaker, Verdict
from ..rulepack import RulePack, RuleSpec


@dataclass
class Outcome:
    verdict: Verdict
    evidence: list[Evidence] = field(default_factory=list)
    metadata: list[str] = field(default_factory=list)  # non-transcript deterministic evidence
    reason: str = ""
    na_reason: str | None = None  # set when verdict is NOT_APPLICABLE
    # turns whose text this decision depended on (for ASR-confidence fail-closed, E4)
    read_turns: tuple[int, ...] = ()


@dataclass(frozen=True)
class Ctx:
    call: Call
    pack: RulePack
    spec: RuleSpec
    history: "object | None" = None  # CrossCallStore, injected by the engine

    @property
    def p(self) -> dict:
        return self.spec.params

    def lex(self, name: str) -> re.Pattern:
        return self.pack.lex[name]


RuleFn = Callable[[Ctx], Outcome]


def turns_of(call: Call, speaker: Speaker, after: int = -1) -> list[int]:
    return [t.turn_id for t in call.turns if t.speaker == speaker and t.turn_id > after]


def matches(call: Call, turn_ids: Iterable[int], pat: re.Pattern, skip_negated: bool = False):
    """Yield (turn_id, start, end) for every match of `pat` in the given turns."""
    for tid in turn_ids:
        text = call.turns[tid].text
        for m in pat.finditer(text):
            if skip_negated and is_negated(text, m.start()):
                continue
            yield tid, m.start(), m.end()


def first_match(call: Call, turn_ids: Iterable[int], pat: re.Pattern, skip_negated: bool = False):
    return next(matches(call, turn_ids, pat, skip_negated), None)


def ev(ctx: Ctx, hit: tuple[int, int, int], deterministic: bool = True) -> Evidence:
    return make_evidence(ctx.call, hit[0], hit[1], hit[2], deterministic)


def first_disclosure(ctx: Ctx) -> tuple[int, int, int] | None:
    """Earliest agent statement that discloses debt matters: a debt keyword or any amount."""
    call = ctx.call
    for tid in turns_of(call, Speaker.AGENT):
        text = call.turns[tid].text
        hits = [(m.start(), m.end()) for m in ctx.lex("debt_disclosure").finditer(text)]
        hits += [(a.start, a.end) for a in find_amounts(text)]
        if hits:
            s, e = min(hits)
            return tid, s, e
    return None


def event_turn(call: Call, etype: str, roles: set[str] | None = None) -> int | None:
    for e in call.events:
        if e.type == etype and (roles is None or (e.role or "").upper() in roles):
            return e.turn_id
    return None


def all_turns(call: Call) -> tuple[int, ...]:
    return tuple(t.turn_id for t in call.turns)


def agent_turns(call: Call) -> tuple[int, ...]:
    return tuple(turns_of(call, Speaker.AGENT))


def borrower_turns(call: Call) -> tuple[int, ...]:
    return tuple(turns_of(call, Speaker.BORROWER))


def response_check(ctx: Ctx, trigger_pat: re.Pattern, ok_pat: re.Pattern, k: int,
                   handoff_event: bool = False, label: str = "") -> Outcome:
    """Generic 'borrower says X -> agent must respond with Y within k agent turns' rule.
    EVERY trigger turn is checked, not just the first: a second complaint that is ignored
    is a violation even if the first one was handled."""
    call = ctx.call
    read = all_turns(call)
    trig_turns = sorted({h[0] for h in matches(call, borrower_turns(call), trigger_pat)})
    if not trig_turns:
        return no_trigger(label, read)
    for tt in trig_turns:
        trig = first_match(call, [tt], trigger_pat)
        window = turns_of(call, Speaker.AGENT, after=tt)[:k]
        limit = window[-1] if len(window) == k else len(call.turns)
        if handoff_event and any(e.type == "HANDOFF" and tt < e.turn_id <= limit for e in call.events):
            continue
        if first_match(call, window, ok_pat, skip_negated=True):
            continue
        why = "no agent response before call ended" if not window else f"not handled within {k} agent turns"
        return Outcome(Verdict.VIOLATION, [ev(ctx, trig)], reason=f"{label} trigger at turn {tt}: {why}",
                       read_turns=read)
    n = len(trig_turns)
    return Outcome(Verdict.PASS, reason=f"{label}: {n} trigger{'s' * (n > 1)} handled", read_turns=read)


def no_trigger(label: str, read: tuple[int, ...]) -> Outcome:
    return Outcome(Verdict.NOT_APPLICABLE, reason=f"no {label} trigger", na_reason="NO_TRIGGER",
                   read_turns=read)


def semantic_hit(ctx: Ctx, label: str, turn_ids: Iterable[int] | None = None) -> Outcome | None:
    """REVIEW-only semantic check. Returns a VIOLATION outcome carrying NON-deterministic
    evidence, which the engine always downgrades to REVIEW (E6). None if no hit."""
    model = ctx.pack.semantic
    if model is None:
        return None
    call = ctx.call
    tids = list(turn_ids) if turn_ids is not None else list(agent_turns(call))
    for tid in tids:
        text = call.turns[tid].text
        for s, e in sentences(text):
            pred = model.predict(text[s:e])
            p = pred.probs.get(label, 0.0)
            if p >= ctx.pack.semantic_threshold:
                return Outcome(Verdict.VIOLATION, [ev(ctx, (tid, s, e), deterministic=False)],
                               reason=f"semantic model: {label} p={p:.2f}", read_turns=tuple(tids))
    return None
