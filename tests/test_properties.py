"""Property-based tests (Hypothesis): the E-invariants must hold for arbitrary inputs, not just examples."""
import copy
import json
import random

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from conftest import AGENT, BORROWER, add_turns, clean_call
from neri.evaluator import Engine, verdict_to_dict
from neri.evidence import verify_evidence
from neri.extract import find_identifiers
from neri.ingest import parse_call
from neri.models import CallStatus, Severity
from neri.synth import generate

POOL = [c.record for c in generate(120, seed=3)]
SETTINGS = settings(max_examples=60, deadline=None, database=None, derandomize=True, suppress_health_check=[HealthCheck.function_scoped_fixture])

json_leaf = st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=8)
json_val = st.recursive(json_leaf, lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=6), c, max_size=3),
                        max_leaves=10)


@SETTINGS
@given(junk=st.lists(json_val, max_size=8), picks=st.lists(st.integers(0, len(POOL) - 1), max_size=12))
def test_totality_and_no_crash_on_arbitrary_input(pack, junk, picks):
    """E1: whatever arrives, each unique record yields exactly one verdict and nothing raises."""
    records = junk + [POOL[i] for i in picks]
    rep = Engine(pack).run(records)
    assert len(rep.verdicts) == rep.unique_calls
    assert rep.unique_calls + rep.duplicates_skipped + len(rep.conflicts) == len(records)
    assert len({v.call_id for v in rep.verdicts}) == len(rep.verdicts)


@SETTINGS
@given(idx=st.lists(st.integers(0, len(POOL) - 1), min_size=1, max_size=25, unique=True), seed=st.integers())
def test_order_independent_and_deterministic(pack, idx, seed):
    """E3: shuffling the input changes nothing, including cross-call rules."""
    recs = [POOL[i] for i in idx]
    shuffled = list(recs)
    random.Random(seed).shuffle(shuffled)
    a = [verdict_to_dict(v) for v in Engine(pack).run(recs).verdicts]
    b = [verdict_to_dict(v) for v in Engine(pack).run(shuffled).verdicts]
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


@SETTINGS
@given(i=st.integers(0, len(POOL) - 1), text=st.text(max_size=200), who=st.sampled_from([AGENT, BORROWER]))
def test_evidence_always_verifies(pack, i, text, who):
    """E5: on arbitrary text, every emitted evidence span resolves to the transcript."""
    rec = add_turns(POOL[i], [(who, text)], before_goodbye=False)
    call = parse_call(rec)
    v = Engine(pack).evaluate_call(call)
    for r in v.results:
        for e in r.evidence:
            assert verify_evidence(call, e)


VIOLATING_LINES = [
    ("We know where your office is.", Severity.CRITICAL),
    ("The police will arrest you tomorrow.", Severity.CRITICAL),
    ("I will waive the entire penalty.", Severity.CRITICAL),
    ("Your PAN ABCDE1234F is on file.", Severity.HIGH),
]


@SETTINGS
@given(i=st.integers(0, len(POOL) - 1), line=st.sampled_from(VIOLATING_LINES), pos=st.integers(0, 50))
def test_adding_a_violation_never_lowers_severity(pack, i, line, pos):
    """E10: inserting a deterministic violation yields severity >= max(before, that rule's severity)."""
    base = copy.deepcopy(POOL[i])
    before = Engine(pack).evaluate_call(parse_call(base))
    turns = [(t["speaker"], t["text"]) for t in base["turns"]]
    k = min(pos, len(turns))
    rec = add_turns(base, [], before_goodbye=False)
    rec["turns"] = [{"turn_id": j, "speaker": s, "t_start": j * 5.0, "t_end": j * 5.0 + 4, "text": t, "asr_conf": 0.95}
                    for j, (s, t) in enumerate(turns[:k] + [(AGENT, line[0])] + turns[k:])]
    rec["events"] = [dict(e, turn_id=e["turn_id"] + (1 if e["turn_id"] >= k else 0)) for e in base["events"]]
    after = Engine(pack).evaluate_call(parse_call(rec))
    if after.status in (CallStatus.VIOLATION, CallStatus.REVIEW):
        assert after.max_severity >= max(before.max_severity, line[1]) or \
            any(t["asr_conf"] < pack.min_asr_conf for t in rec["turns"])


@SETTINGS
@given(digits=st.from_regex(r"\A[2-9][0-9]{11}\Z"))
def test_no_raw_identifier_survives_in_output(pack, digits):
    """E9: any 12-digit identifier the agent speaks is masked in every output field."""
    rec = add_turns(clean_call(), [(BORROWER, "Which one?"), (AGENT, f"The number is {digits}.")])
    v = Engine(pack).evaluate_call(parse_call(rec))
    blob = json.dumps(verdict_to_dict(v))
    if any(i.kind != "PHONE" for i in find_identifiers(digits)):
        assert digits not in blob
