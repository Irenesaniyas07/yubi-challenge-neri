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

from .extract import compile_phrases
from .semantic import IntentModel, load_model

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
from .models import Severity

BASES = {"REGULATORY", "SECURITY", "POLICY"}

# Code-level manifest: the configuration cannot remove a rule, relabel its basis or weaken its
# enforcement. A rule pack may only tune parameters, lexicons and (for CONFIGURABLE rules) enabled.
MANIFEST: dict[str, tuple[str, str]] = {
    "R1": ("REGULATORY", "HARD"), "R2": ("REGULATORY", "HARD"), "R3": ("REGULATORY", "HARD"),
    "R4": ("REGULATORY", "HARD"), "R5": ("REGULATORY", "HARD"), "R6": ("REGULATORY", "PARAMETERISED"),
    "R7": ("REGULATORY", "HARD"), "R8": ("REGULATORY", "PARAMETERISED"), "R9": ("REGULATORY", "PARAMETERISED"),
    "S1": ("SECURITY", "HARD"), "S2": ("SECURITY", "HARD"), "S3": ("SECURITY", "HARD"), "S4": ("SECURITY", "HARD"),
    "P1": ("POLICY", "CONFIGURABLE"), "P2": ("POLICY", "CONFIGURABLE"), "P3": ("POLICY", "CONFIGURABLE"),
    "P4": ("POLICY", "CONFIGURABLE"),
}
ENFORCEMENTS = {"HARD", "PARAMETERISED", "CONFIGURABLE"}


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
        if not 0.0 < thr < 1.0:
            raise RulePackError("semantic threshold must be in (0, 1)")
        model = load_model(str(corpus))

    ids = {r.id for r in rules}
    missing = sorted(set(MANIFEST) - ids)
    if missing:
        raise RulePackError(f"rule pack omits mandatory rules: {missing}")
    unknown = sorted(ids - set(MANIFEST))
    if unknown:
        raise RulePackError(f"rule pack defines rules with no implementation: {unknown}")
    for r in rules:
        want = MANIFEST[r.id]
        if (r.basis, r.enforcement) != want:
            raise RulePackError(f"{r.id}: basis/enforcement must be {want[0]}/{want[1]}, got {r.basis}/{r.enforcement}")
    scope = raw.get("scope") or {}

    return RulePack(
        version=str(raw["version"]),
        regulator_tz=raw.get("regulator_tz", "Asia/Kolkata"),
        min_asr_conf=float(raw.get("min_asr_conf", 0.6)),
        amount_tolerance=float(raw.get("amount_tolerance_inr", 1.0)),
        lex=lex,
        lang_requests=langs,
        rules=tuple(rules),
        semantic=model,
        semantic_threshold=thr,
        require_default_status=bool(scope.get("require_default_status", False)),
    )
