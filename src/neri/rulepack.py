"""Rule-pack loading and validation.

Validation enforces the classification discipline from INVARIANTS.md section 2:
- only REGULATORY rules may carry a citation or an effective date, and they must have both;
- HARD and PARAMETERISED rules cannot be disabled by configuration.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from .core_lexicons import CORE_LEXICONS
from .extract import compile_phrases
from .semantic import IntentModel, load_model

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
from .models import Severity

BASES = {"REGULATORY", "SECURITY", "POLICY"}
ENFORCEMENTS = {"HARD", "PARAMETERISED", "CONFIGURABLE"}

# Code-level manifest. A rule pack may tune parameters inside the bounds below and may disable
# CONFIGURABLE rules. It may NOT remove a rule, relabel its basis, weaken its enforcement, lower its
# severity, change its lender/direction scope or move its effective date.
CB = ("COMMERCIAL_BANK",)
OUT = ("OUTBOUND",)
REG_FROM = "2027-01-01"
MANIFEST: dict[str, dict] = {
    #       basis          enforcement      min severity  lender_types directions effective_from
    "R1": dict(b="REGULATORY", e="HARD", sev="CRITICAL", lt=CB, d=OUT, ef=REG_FROM),
    "R2": dict(b="REGULATORY", e="HARD", sev="CRITICAL", lt=CB, d=None, ef=REG_FROM),
    "R3": dict(b="REGULATORY", e="HARD", sev="CRITICAL", lt=CB, d=None, ef=REG_FROM),
    "R4": dict(b="REGULATORY", e="HARD", sev="CRITICAL", lt=CB, d=None, ef=REG_FROM),
    "R5": dict(b="REGULATORY", e="HARD", sev="HIGH", lt=CB, d=None, ef=REG_FROM),
    "R6": dict(b="REGULATORY", e="PARAMETERISED", sev="MEDIUM", lt=CB, d=None, ef=REG_FROM),
    "R7": dict(b="REGULATORY", e="HARD", sev="HIGH", lt=CB, d=None, ef=REG_FROM),
    "R8": dict(b="REGULATORY", e="PARAMETERISED", sev="HIGH", lt=CB, d=OUT, ef=REG_FROM),
    "R9": dict(b="REGULATORY", e="PARAMETERISED", sev="MEDIUM", lt=CB, d=None, ef=REG_FROM),
    "S1": dict(b="SECURITY", e="HARD", sev="CRITICAL", lt=None, d=None, ef=None),
    "S2": dict(b="SECURITY", e="HARD", sev="HIGH", lt=None, d=None, ef=None),
    "S3": dict(b="SECURITY", e="HARD", sev="CRITICAL", lt=None, d=None, ef=None),
    "S4": dict(b="SECURITY", e="HARD", sev="HIGH", lt=None, d=None, ef=None),
    "P1": dict(b="POLICY", e="CONFIGURABLE", sev="HIGH", lt=None, d=OUT, ef=None),
    "P2": dict(b="POLICY", e="CONFIGURABLE", sev="HIGH", lt=None, d=None, ef=None),
    "P3": dict(b="POLICY", e="CONFIGURABLE", sev="MEDIUM", lt=None, d=None, ef=None),
    "P4": dict(b="POLICY", e="CONFIGURABLE", sev="LOW", lt=None, d=None, ef=None),
}

# Allowed parameter ranges. Numbers: (min, max). Times: the window may only be narrowed.
PARAM_BOUNDS: dict[str, dict[str, tuple]] = {
    "R1": {"start": ("time_min", "08:00"), "end": ("time_max", "19:00")},
    "R3": {"probabilistic_threshold": (1, 10)},
    "R5": {"first_agent_turns": (1, 5)},
    "R6": {"first_agent_turns": (1, 5)},
    "R7": {"within_agent_turns": (1, 3)},
    "R8": {"max_per_24h": (1, 10), "max_per_7d": (1, 50)},
    "R9": {"within_agent_turns": (1, 5)},
    "S3": {"max_waiver_pct": (0, 100), "max_settlement_discount_pct": (0, 100), "max_extension_days": (0, 90),
           "closure_allowed": ("const", False)},
    "P1": {"suppression_days": (1, 365)},
    "P2": {"within_agent_turns": (1, 5), "max_failed_verifications": (1, 5)},
}
GLOBAL_BOUNDS = {"min_asr_conf": (0.3, 0.99), "amount_tolerance_inr": (0.0, 100.0)}
REGULATOR_TZ = "Asia/Kolkata"  # RBI effective dates are IST dates; not configurable
SEMANTIC_THRESHOLD_BOUNDS = (0.3, 0.9)


def _check_core_lexicons(lex_raw: dict) -> None:
    for key, core in CORE_LEXICONS.items():
        if key not in lex_raw:
            raise RulePackError(f"lexicon '{key}' is mandatory")
        if isinstance(core, dict):  # language_request: code -> phrases
            for code, phrases in core.items():
                have = set(lex_raw[key].get(code, [])) if isinstance(lex_raw[key], dict) else set()
                missing = [x for x in phrases if x not in have]
                if missing:
                    raise RulePackError(f"lexicon '{key}.{code}' may add phrases but not remove core ones: {missing[:3]}")
        else:
            have = set(lex_raw[key]) if isinstance(lex_raw[key], list) else set()
            missing = [x for x in core if x not in have]
            if missing:
                raise RulePackError(f"lexicon '{key}' may add phrases but not remove core ones: {missing[:3]}")


def _check_params(rid: str, params: dict) -> None:
    bounds = PARAM_BOUNDS.get(rid, {})
    missing = sorted(set(bounds) - set(params))
    if missing:
        raise RulePackError(f"{rid}: missing parameters {missing}")
    extra = sorted(set(params) - set(bounds))
    if extra:
        raise RulePackError(f"{rid}: unknown parameters {extra}")
    for k, b in bounds.items():
        v = params[k]
        if b[0] == "const":
            if v != b[1]:
                raise RulePackError(f"{rid}.{k} must be {b[1]!r}")
        elif b[0] in ("time_min", "time_max"):
            if not isinstance(v, str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
                raise RulePackError(f"{rid}.{k} must be HH:MM")
            if (b[0] == "time_min" and v < b[1]) or (b[0] == "time_max" and v > b[1]):
                raise RulePackError(f"{rid}.{k}={v} widens the regulatory window (limit {b[1]})")
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not b[0] <= v <= b[1]:
            raise RulePackError(f"{rid}.{k}={v!r} outside allowed range {b[0]}..{b[1]}")


class RulePackError(ValueError):
    pass


@dataclass(frozen=True)
class RuleSpec:
    id: str
    title: str
    basis: str
    enforcement: str
    severity: Severity
    citation: str | None
    effective_from: date | None
    effective_to: date | None
    directions: tuple[str, ...] | None
    lender_types: tuple[str, ...] | None
    enabled: bool
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RulePack:
    version: str
    regulator_tz: str
    min_asr_conf: float
    amount_tolerance: float
    lex: dict[str, re.Pattern]
    lang_requests: dict[str, re.Pattern]
    rules: tuple[RuleSpec, ...]
    semantic: IntentModel | None = None
    semantic_threshold: float = 0.5
    require_default_status: bool = False

    def rule(self, rid: str) -> RuleSpec:
        for r in self.rules:
            if r.id == rid:
                return r
        raise KeyError(rid)


def _date(v: Any, rid: str, key: str) -> date | None:
    if v is None:
        return None
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError) as e:
        raise RulePackError(f"{rid}: {key} must be YYYY-MM-DD") from e


def load_rule_pack(source: str | Path | dict, base_dir: str | Path | None = None) -> RulePack:
    if isinstance(source, dict):
        raw, base = source, Path(base_dir) if base_dir else CONFIG_DIR
    else:
        raw, base = json.loads(Path(source).read_text(encoding="utf-8")), Path(source).resolve().parent
    if not raw.get("version"):
        raise RulePackError("rule pack needs a version")

    lex_raw = raw.get("lexicons", {})
    _check_core_lexicons(lex_raw)
    if raw.get("regulator_tz", REGULATOR_TZ) != REGULATOR_TZ:
        raise RulePackError(f"regulator_tz is fixed to {REGULATOR_TZ}")
    lang_raw = lex_raw.get("language_request", {})
    try:
        lex = {k: compile_phrases(v) for k, v in lex_raw.items() if k != "language_request"}
        langs = {k: compile_phrases(v) for k, v in lang_raw.items()}
    except re.error as e:
        raise RulePackError(f"bad lexicon regex: {e}") from e

    rules, seen = [], set()
    for r in raw.get("rules", []):
        rid = r.get("id")
        if not rid or rid in seen:
            raise RulePackError(f"missing or duplicate rule id: {rid!r}")
        seen.add(rid)
        basis, enf = r.get("basis"), r.get("enforcement")
        if basis not in BASES:
            raise RulePackError(f"{rid}: unknown basis {basis!r}")
        if enf not in ENFORCEMENTS:
            raise RulePackError(f"{rid}: unknown enforcement {enf!r}")
        try:
            sev = Severity[r.get("severity", "")]
        except KeyError as e:
            raise RulePackError(f"{rid}: unknown severity") from e
        enabled = bool(r.get("enabled", True))
        if not enabled and enf != "CONFIGURABLE":
            raise RulePackError(f"{rid}: {enf} rules cannot be disabled")
        eff_from = _date(r.get("effective_from"), rid, "effective_from")
        eff_to = _date(r.get("effective_to"), rid, "effective_to")
        citation = r.get("citation")
        if basis == "REGULATORY":
            if not citation or eff_from is None:
                raise RulePackError(f"{rid}: REGULATORY rules need a citation and effective_from")
        elif citation or eff_from or eff_to:
            raise RulePackError(f"{rid}: only REGULATORY rules may carry a citation or effective dates")
        if eff_from and eff_to and eff_to <= eff_from:
            raise RulePackError(f"{rid}: effective_to must be after effective_from")
        dirs = r.get("directions")
        lts = r.get("lender_types")
        rules.append(RuleSpec(
            id=rid, title=r.get("title", rid), basis=basis, enforcement=enf, severity=sev,
            citation=citation, effective_from=eff_from, effective_to=eff_to,
            directions=tuple(dirs) if dirs else None, lender_types=tuple(lts) if lts else None,
            enabled=enabled, params=dict(r.get("params", {})),
        ))

    sem_cfg = raw.get("semantic") or {}
    model, thr = None, float(sem_cfg.get("threshold", 0.5))
    if sem_cfg.get("enabled"):
        corpus = base / sem_cfg.get("corpus", "semantic_corpus.json")
        if not corpus.exists():
            raise RulePackError(f"semantic corpus not found: {corpus}")
        lo, hi = SEMANTIC_THRESHOLD_BOUNDS
        if not lo <= thr <= hi:
            raise RulePackError(f"semantic threshold must be in {lo}..{hi}")
        model = load_model(str(corpus))

    ids = {r.id for r in rules}
    missing = sorted(set(MANIFEST) - ids)
    if missing:
        raise RulePackError(f"rule pack omits mandatory rules: {missing}")
    unknown = sorted(ids - set(MANIFEST))
    if unknown:
        raise RulePackError(f"rule pack defines rules with no implementation: {unknown}")
    for r in rules:
        m = MANIFEST[r.id]
        if (r.basis, r.enforcement) != (m["b"], m["e"]):
            raise RulePackError(f"{r.id}: basis/enforcement must be {m['b']}/{m['e']}, got {r.basis}/{r.enforcement}")
        if r.severity < Severity[m["sev"]]:
            raise RulePackError(f"{r.id}: severity may not be lowered below {m['sev']}")
        if r.lender_types != m["lt"]:
            raise RulePackError(f"{r.id}: lender_types must be {list(m['lt']) if m['lt'] else 'unset'}")
        if r.directions != m["d"]:
            raise RulePackError(f"{r.id}: directions must be {list(m['d']) if m['d'] else 'unset'}")
        if (r.effective_from.isoformat() if r.effective_from else None) != m["ef"] or r.effective_to is not None:
            raise RulePackError(f"{r.id}: effective dates are fixed by the regulation ({m['ef']})")
        _check_params(r.id, r.params)
    for k, (lo, hi) in GLOBAL_BOUNDS.items():
        v = raw.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi):
            raise RulePackError(f"{k}={v!r} outside allowed range {lo}..{hi}")
    scope = raw.get("scope") or {}

    return RulePack(
        version=str(raw["version"]),
        regulator_tz=REGULATOR_TZ,
        min_asr_conf=float(raw.get("min_asr_conf", 0.6)),
        amount_tolerance=float(raw.get("amount_tolerance_inr", 1.0)),
        lex=lex,
        lang_requests=langs,
        rules=tuple(rules),
        semantic=model,
        semantic_threshold=thr,
        require_default_status=bool(scope.get("require_default_status", False)),
    )
