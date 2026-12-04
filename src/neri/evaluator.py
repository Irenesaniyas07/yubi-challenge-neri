"""The engine. Owns every cross-cutting guarantee so individual rules cannot break them:

E1 totality       every unique call_id -> exactly one verdict (ingest failures included)
E2 idempotency    duplicate (call_id, content_hash) is skipped; never double-counted in history
E3 determinism    calls processed in (call_start, call_id) order; no clocks or randomness
E4 fail-closed    missing scope data or low ASR confidence -> UNVERIFIABLE, never PASS
E5 evidence       every evidence span is re-verified against the transcript
E6 provenance     VIOLATION needs deterministic evidence, otherwise downgraded to REVIEW
E7 temporal       effective dates judged on the call date in the regulator's time zone
E10 monotonic     call severity = max over findings
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .audit import AuditLog
from .evidence import verify_evidence
from .ingest import IngestError, content_hash, parse_call
from .models import (Call, CallStatus, CallVerdict, NAReason, RuleResult, Severity, Speaker, Verdict)
from .rulepack import RulePack, RuleSpec
from .rules import METADATA_RULES, REGISTRY, CrossCallStore, Ctx, Outcome
from .rules.common import first_match


@dataclass
class RunReport:
    records_in: int = 0
    unique_calls: int = 0
    duplicates_skipped: int = 0
    conflicts: list[str] = field(default_factory=list)
    verdicts: list[CallVerdict] = field(default_factory=list)


def _na(spec: RuleSpec, reason: NAReason | str, why: str = "") -> RuleResult:
    return RuleResult(spec.id, Verdict.NOT_APPLICABLE, Severity.NONE, (), f"{NAReason(reason).value}{': ' + why if why else ''}")


class Engine:
    def __init__(self, pack: RulePack, audit: AuditLog | None = None):
        missing = [r.id for r in pack.rules if r.id not in REGISTRY]
        if missing:
            raise ValueError(f"rule pack references unimplemented rules: {missing}")
        self.pack = pack
        self.audit = audit
        self.history = CrossCallStore()
        self._seen: dict[str, str] = {}
        self._reg_tz = ZoneInfo(pack.regulator_tz)

    # -------------------------------------------------------------- single rule

    def _evaluate_rule(self, spec: RuleSpec, call: Call) -> RuleResult:
        if not spec.enabled:
            return _na(spec, NAReason.RULE_DISABLED_BY_POLICY)
        if spec.lender_types is not None:
            if not call.lender_type:
                return RuleResult(spec.id, Verdict.UNVERIFIABLE, Severity.NONE, (), "missing lender_type")
            if call.lender_type not in spec.lender_types:
                return _na(spec, NAReason.OUT_OF_SCOPE_LENDER_TYPE, call.lender_type)
        if spec.directions is not None and call.direction.value not in spec.directions:
            return _na(spec, NAReason.OUT_OF_SCOPE_DIRECTION, call.direction.value)
        if spec.effective_from is not None:
            if call.call_start is None:
                return RuleResult(spec.id, Verdict.UNVERIFIABLE, Severity.NONE, (),
                                  "missing call_start: cannot decide whether rule is in force")
            d = call.call_start.astimezone(self._reg_tz).date()
            if d < spec.effective_from:
                return _na(spec, NAReason.BEFORE_EFFECTIVE_DATE, f"call date {d} < {spec.effective_from}")
            if spec.effective_to is not None and d >= spec.effective_to:
                return _na(spec, NAReason.AFTER_SUNSET, f"call date {d} >= {spec.effective_to}")

        out: Outcome = REGISTRY[spec.id](Ctx(call, self.pack, spec, self.history))
        return self._post_process(spec, call, out)

    def _post_process(self, spec: RuleSpec, call: Call, out: Outcome) -> RuleResult:
        verdict, reason = out.verdict, out.reason
        # E5: evidence must resolve to the transcript, or the result is not trustworthy.
        if not all(verify_evidence(call, e) for e in out.evidence):
            return RuleResult(spec.id, Verdict.UNVERIFIABLE, Severity.NONE, (), "internal error: evidence did not verify")

        if verdict == Verdict.PASS and spec.id not in METADATA_RULES and not out.read_turns:
            # nothing was read: an empty (or one-sided) transcript is not evidence of compliance
            return RuleResult(spec.id, Verdict.UNVERIFIABLE, Severity.NONE, (), f"no transcript text to check ({reason})")

        low = {t for t in out.read_turns if call.turns[t].asr_conf < self.pack.min_asr_conf}
        if verdict == Verdict.PASS or (verdict == Verdict.NOT_APPLICABLE and out.na_reason == NAReason.NO_TRIGGER.value):
            if low:  # E4: a garbled turn might hide the violation or trigger
                verdict, reason = Verdict.UNVERIFIABLE, f"low ASR confidence on turns {sorted(low)} ({reason})"
        elif verdict == Verdict.VIOLATION:
            solid = [e for e in out.evidence if e.deterministic and e.turn_id not in low]
            if not solid and not out.metadata:  # E6
                why = "probabilistic" if all(not e.deterministic for e in out.evidence) else "low-ASR-confidence"
                verdict, reason = Verdict.REVIEW, f"{reason} [downgraded: only {why} evidence]"

        if verdict == Verdict.NOT_APPLICABLE:
            reason = f"{out.na_reason or ''}: {reason}".strip(": ")
        if out.metadata:
            reason = f"{reason} | {'; '.join(out.metadata)}"
        sev = spec.severity if verdict in (Verdict.VIOLATION, Verdict.REVIEW) else Severity.NONE
        return RuleResult(spec.id, verdict, sev, tuple(out.evidence), reason)

    # -------------------------------------------------------------- single call

    def evaluate_call(self, call: Call) -> CallVerdict:
        results = tuple(self._evaluate_rule(spec, call) for spec in self.pack.rules)
        verdicts = {r.verdict for r in results}
        if Verdict.VIOLATION in verdicts:
            status = CallStatus.VIOLATION
        elif Verdict.REVIEW in verdicts:
            status = CallStatus.REVIEW
        elif Verdict.UNVERIFIABLE in verdicts:
            status = CallStatus.UNVERIFIABLE
        elif Verdict.PASS in verdicts:
            status = CallStatus.PASS
        else:
            status = CallStatus.NO_APPLICABLE_RULES
        max_sev = max((r.severity for r in results), default=Severity.NONE)
        return CallVerdict(call.call_id, call.content_hash, self.pack.version, status, max_sev, results)

    def _stop_time(self, call: Call) -> datetime | None:
        hit = first_match(call, [t.turn_id for t in call.turns if t.speaker == Speaker.BORROWER],
                          self.pack.lex["stop_request"])
        if hit is None or call.call_start is None:
            return None
        return call.call_start + timedelta(seconds=call.turns[hit[0]].t_start)

    # -------------------------------------------------------------- batch

    def run(self, records: Iterable[Any]) -> RunReport:
        rep = RunReport()
        parsed: list[Call] = []
        errors: list[CallVerdict] = []
        for i, raw in enumerate(records):
            rep.records_in += 1
            cid = raw.get("call_id") if isinstance(raw, dict) and isinstance(raw.get("call_id"), str) else None
            h = content_hash(raw) if isinstance(raw, (dict, list)) else content_hash({"_raw": repr(raw)})
            key = cid if cid else f"INVALID#{h[:16]}"
            if key in self._seen:
                if self._seen[key] == h:
                    rep.duplicates_skipped += 1
                else:
                    rep.conflicts.append(key)
                continue
            self._seen[key] = h
            rep.unique_calls += 1
            try:
                parsed.append(parse_call(raw))
            except IngestError as e:
                errors.append(CallVerdict(key, h, self.pack.version, CallStatus.INGEST_ERROR, Severity.NONE, (), str(e)))

        far = datetime.max.replace(tzinfo=timezone.utc)
        parsed.sort(key=lambda c: (c.call_start.astimezone(timezone.utc) if c.call_start else far, c.call_id))
        for v in sorted(errors, key=lambda x: x.call_id):
            self._emit(rep, v)
        for call in parsed:
            v = self.evaluate_call(call)
            self.history.record(call, self._stop_time(call))
            self._emit(rep, v)
        return rep

    def _emit(self, rep: RunReport, v: CallVerdict) -> None:
        rep.verdicts.append(v)
        if self.audit is not None:
            self.audit.append(verdict_to_dict(v))


def verdict_to_dict(v: CallVerdict) -> dict:
    return {
        "call_id": v.call_id,
        "content_hash": v.content_hash,
        "rule_pack_version": v.rule_pack_version,
        "status": v.status.value,
        "max_severity": v.max_severity.name,
        "error": v.error,
        "results": [
            {
                "rule_id": r.rule_id,
                "verdict": r.verdict.value,
                "severity": r.severity.name,
                "reason": r.reason,
                "evidence": [
                    {"turn_id": e.turn_id, "start": e.start, "end": e.end, "quote_sha256": e.quote_sha256,
                     "redacted_quote": e.redacted_quote, "deterministic": e.deterministic}
                    for e in r.evidence
                ],
            }
            for r in v.results
        ],
    }
