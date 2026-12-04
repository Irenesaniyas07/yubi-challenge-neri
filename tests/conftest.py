import copy
from pathlib import Path

import pytest

from neri.evaluator import Engine
from neri.ingest import parse_call
from neri.rulepack import load_rule_pack

PACK_PATH = Path(__file__).resolve().parents[1] / "config" / "rule_pack.json"

AGENT, BORROWER = "AGENT", "BORROWER"


def clean_call(**over) -> dict:
    """A fully compliant call. Tests mutate one thing at a time."""
    turns = [
        (AGENT, "Good morning, this is Aira, a virtual assistant calling from Kaveri Bank. "
                "This call is being recorded for quality purposes."),
        (BORROWER, "Yes, speaking."),
        (AGENT, "For verification, please confirm your date of birth."),
        (BORROWER, "It is the twelfth of March."),
        (AGENT, "Thank you. Your outstanding amount is Rs 12,450 on account XXXX4417."),
        (BORROWER, "Okay."),
        (AGENT, "Thank you for your time. Goodbye."),
    ]
    rec = {
        "call_id": "c-1",
        "lender_id": "L-1",
        "lender_name": "Kaveri Bank",
        "lender_type": "COMMERCIAL_BANK",
        "borrower_id": "B-1",
        "direction": "OUTBOUND",
        "call_start": "2027-01-05T10:00:00+05:30",
        "borrower_tz": "Asia/Kolkata",
        "account": {"amount_due": 12450.0, "currency": "INR", "masked_account": "XXXX4417",
                    "known_amounts": {"late_fee": 500.0}},
        "consents": [],
        "events": [{"type": "PARTY_CONFIRMED", "turn_id": 3, "role": "BORROWER"},
                   {"type": "VERIFICATION_PASSED", "turn_id": 3}],
        "turns": [{"turn_id": i, "speaker": s, "t_start": i * 5.0, "t_end": i * 5.0 + 4.0, "text": t,
                   "asr_conf": 0.95} for i, (s, t) in enumerate(turns)],
    }
    rec.update(over)
    return rec


def set_turns(rec: dict, turns: list[tuple[str, str]]) -> dict:
    rec = copy.deepcopy(rec)
    rec["turns"] = [{"turn_id": i, "speaker": s, "t_start": i * 5.0, "t_end": i * 5.0 + 4.0, "text": t,
                     "asr_conf": 0.95} for i, (s, t) in enumerate(turns)]
    return rec


def add_turns(rec: dict, extra: list[tuple[str, str]], before_goodbye: bool = True) -> dict:
    """Insert turns before the closing agent line."""
    base = [(t["speaker"], t["text"]) for t in rec["turns"]]
    tail = [base.pop()] if before_goodbye else []
    out = set_turns(rec, base + extra + tail)
    out["events"] = copy.deepcopy(rec["events"])
    return out


@pytest.fixture(scope="session")
def pack():
    return load_rule_pack(PACK_PATH)


@pytest.fixture
def engine(pack):
    return Engine(pack)


@pytest.fixture
def evaluate(pack):
    """Evaluate one record with a fresh engine; return {rule_id: RuleResult} plus the verdict."""
    def _eval(rec: dict):
        v = Engine(pack).evaluate_call(parse_call(rec))
        return {r.rule_id: r for r in v.results}, v
    return _eval
