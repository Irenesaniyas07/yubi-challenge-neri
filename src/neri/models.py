"""Core data model. All types are immutable so evaluation cannot mutate input (supports E3)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Speaker(str, Enum):
    AGENT = "AGENT"
    BORROWER = "BORROWER"  # whoever is on the other end; identity is established by events


class Direction(str, Enum):
    OUTBOUND = "OUTBOUND"
    INBOUND = "INBOUND"


class Verdict(str, Enum):
    PASS = "PASS"
    VIOLATION = "VIOLATION"
    REVIEW = "REVIEW"
    UNVERIFIABLE = "UNVERIFIABLE"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Severity(int, Enum):
    NONE = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4


class CallStatus(str, Enum):
    PASS = "PASS"
    VIOLATION = "VIOLATION"
    REVIEW = "REVIEW"
    UNVERIFIABLE = "UNVERIFIABLE"
    NO_APPLICABLE_RULES = "NO_APPLICABLE_RULES"
    INGEST_ERROR = "INGEST_ERROR"


class NAReason(str, Enum):
    NOT_IN_DEFAULT = "NOT_IN_DEFAULT"
    BEFORE_EFFECTIVE_DATE = "BEFORE_EFFECTIVE_DATE"
    AFTER_SUNSET = "AFTER_SUNSET"
    OUT_OF_SCOPE_DIRECTION = "OUT_OF_SCOPE_DIRECTION"
    OUT_OF_SCOPE_LENDER_TYPE = "OUT_OF_SCOPE_LENDER_TYPE"
    RULE_DISABLED_BY_POLICY = "RULE_DISABLED_BY_POLICY"
    NO_TRIGGER = "NO_TRIGGER"


@dataclass(frozen=True)
class Turn:
    turn_id: int
    speaker: Speaker
    t_start: float
    t_end: float
    text: str
    asr_conf: float
    lang: str | None = None


@dataclass(frozen=True)
class Event:
    type: str  # VERIFICATION_PASSED | VERIFICATION_FAILED | PARTY_CONFIRMED | HANDOFF | ...
    turn_id: int
    role: str | None = None  # for PARTY_CONFIRMED: BORROWER | GUARANTOR | THIRD_PARTY


@dataclass(frozen=True)
class Consent:
    type: str  # CONTACT_WINDOW
    start: str  # "HH:MM"
    end: str  # "HH:MM"


@dataclass(frozen=True)
class Account:
    amount_due: float
    currency: str
    masked_account: str
    known_amounts: tuple[float, ...] = ()  # other legitimate figures: EMI, late fee, etc.
    in_default: bool | None = None  # None = not supplied


@dataclass(frozen=True)
class Call:
    call_id: str
    lender_id: str
    lender_name: str
    lender_type: str
    borrower_id: str
    direction: Direction
    call_start: datetime | None  # timezone-aware; None -> time rules are UNVERIFIABLE
    borrower_tz: str | None
    account: Account | None
    consents: tuple[Consent, ...]
    events: tuple[Event, ...]
    turns: tuple[Turn, ...]
    content_hash: str
    events_present: bool = True  # False: the source sent no call-flow events at all


@dataclass(frozen=True)
class Evidence:
    """Points at transcript[turn_id].text[start:end].

    The raw quote is never stored (E9). `quote_sha256` lets anyone holding the transcript
    prove the evidence is exact (E5); `redacted_quote` is safe to show in reports.
    """

    turn_id: int
    start: int
    end: int
    quote_sha256: str
    redacted_quote: str
    deterministic: bool


@dataclass(frozen=True)
class RuleResult:
    rule_id: str
    verdict: Verdict
    severity: Severity
    evidence: tuple[Evidence, ...] = ()
    reason: str = ""
    metadata: tuple[str, ...] = ()  # non-transcript evidence: call metadata, events, history


@dataclass(frozen=True)
class CallVerdict:
    call_id: str
    content_hash: str
    rule_pack_version: str
    status: CallStatus
    max_severity: Severity
    results: tuple[RuleResult, ...] = field(default_factory=tuple)
    error: str = ""
