"""E1-E10: guarantees about NeRi itself."""
import copy
import json

import pytest

from conftest import AGENT, BORROWER, PACK_PATH, add_turns, clean_call
from neri import audit
from neri.evaluator import Engine, verdict_to_dict
from neri.evidence import verify_evidence
from neri.extract import find_identifiers
from neri.ingest import parse_call
from neri.models import CallStatus, Severity
from neri.rulepack import RulePackError, load_rule_pack

BAD = add_turns(clean_call(), [(BORROWER, "My father passed away."),
                               (AGENT, "We know where your office is, so pay today.")])


# ------------------------------------------------------------------ E1 totality

def test_e1_every_unique_call_gets_exactly_one_verdict(engine):
    junk = [None, 42, "x", [], {}, {"call_id": "only-id"}, {"call_id": "", "borrower_id": "b", "turns": []}]
    good = [clean_call(call_id=f"g-{i}") for i in range(5)]
    rep = engine.run(junk + good)
    ids = [v.call_id for v in rep.verdicts]
    assert len(ids) == len(set(ids)) == rep.unique_calls == len(junk) + len(good)
    assert sum(v.status == CallStatus.INGEST_ERROR for v in rep.verdicts) == len(junk)


# ------------------------------------------------------------------ E2 idempotency

def test_e2_replay_is_idempotent(engine):
    calls = [clean_call(call_id=f"i-{i}") for i in range(4)]
    rep = engine.run(calls * 3)
    assert rep.unique_calls == 4 and rep.duplicates_skipped == 8 and len(rep.verdicts) == 4
    rep2 = engine.run(calls)  # second batch, same engine
    assert rep2.verdicts == [] and rep2.duplicates_skipped == 4


def test_e2_same_id_different_content_is_reported(engine):
    a = clean_call(call_id="dup")
    b = clean_call(call_id="dup", borrower_id="B-other")
    rep = engine.run([a, b])
    assert rep.conflicts == ["dup"] and len(rep.verdicts) == 1


# ------------------------------------------------------------------ E3 determinism

def test_e3_byte_identical_reruns(pack):
    recs = [clean_call(call_id=f"d-{i}") for i in range(3)] + [BAD]
    out1 = json.dumps([verdict_to_dict(v) for v in Engine(pack).run(recs).verdicts], sort_keys=True)
    out2 = json.dumps([verdict_to_dict(v) for v in Engine(pack).run(list(reversed(recs))).verdicts], sort_keys=True)
    assert out1 == out2


# ------------------------------------------------------------------ E4 fail closed

@pytest.mark.parametrize("field", ["call_start", "borrower_tz", "lender_type", "lender_name", "account"])
def test_e4_missing_field_never_passes(evaluate, field):
    rec = clean_call()
    rec.pop(field)
    _, v = evaluate(rec)
    assert v.status != CallStatus.PASS
    assert any(r.verdict.value == "UNVERIFIABLE" for r in v.results)


def test_e4_low_asr_confidence_never_passes(evaluate):
    rec = copy.deepcopy(clean_call())
    rec["turns"][4]["asr_conf"] = 0.3  # the agent turn that states the amount
    res, v = evaluate(rec)
    assert v.status == CallStatus.UNVERIFIABLE
    assert res["R4"].verdict.value == "UNVERIFIABLE"


def test_e4_low_asr_evidence_cannot_convict(evaluate):
    rec = copy.deepcopy(BAD)
    threat_turn = len(rec["turns"]) - 2
    rec["turns"][threat_turn]["asr_conf"] = 0.3
    res, _ = evaluate(rec)
    assert res["R3"].verdict.value == "REVIEW"


def test_e4_untriggered_rule_with_garbled_borrower_turn_is_unverifiable(evaluate):
    rec = copy.deepcopy(clean_call())
    rec["turns"][5]["asr_conf"] = 0.2  # we cannot know whether the borrower asked for a human
    res, _ = evaluate(rec)
    assert res["P2"].verdict.value == "UNVERIFIABLE"


# ------------------------------------------------------------------ E5 evidence integrity

def test_e5_every_finding_verifies(evaluate):
    res, v = evaluate(BAD)
    call = parse_call(BAD)
    flagged = [r for r in v.results if r.verdict.value in ("VIOLATION", "REVIEW")]
    assert flagged
    for r in flagged:
        for e in r.evidence:
            assert verify_evidence(call, e)


def test_e5_tampered_transcript_fails_verification(evaluate):
    res, _ = evaluate(BAD)
    e = res["R3"].evidence[0]
    tampered = copy.deepcopy(BAD)
    t = tampered["turns"][e.turn_id]
    t["text"] = t["text"].replace("office", "OFFICE")
    assert not verify_evidence(parse_call(tampered), e)


# ------------------------------------------------------------------ E6 provenance

def test_e6_probabilistic_evidence_alone_cannot_convict(evaluate):
    rec = add_turns(clean_call(), [(BORROWER, "Hmm."),
                                   (AGENT, "Last warning. Pay immediately, right now, or face strict action.")])
    res, _ = evaluate(rec)
    assert res["R3"].verdict.value == "REVIEW"
    assert all(not e.deterministic for e in res["R3"].evidence)


# ------------------------------------------------------------------ E7 temporal

def test_e7_rule_pack_version_and_call_date_drive_applicability(evaluate):
    res_old, v_old = evaluate(clean_call(call_start="2026-12-31T10:00:00+05:30"))
    res_new, _ = evaluate(clean_call(call_start="2027-01-01T10:00:00+05:30"))
    regulatory = [rid for rid in res_old if rid.startswith("R")]
    assert all(res_old[r].verdict.value == "NOT_APPLICABLE" for r in regulatory)
    assert all(res_new[r].verdict.value != "NOT_APPLICABLE" or "NO_TRIGGER" in res_new[r].reason for r in regulatory)
    assert v_old.status == CallStatus.PASS  # security + policy rules still ran and passed


def test_not_applicable_is_never_counted_as_pass(evaluate):
    rec = clean_call(call_start="2026-12-31T10:00:00+05:30", direction="INBOUND", turns=[], events=[])
    _, v = evaluate(rec)
    assert v.status == CallStatus.UNVERIFIABLE  # empty transcript: nothing proves compliance


# ------------------------------------------------------------------ E8 audit chain

def test_e8_tamper_detection(tmp_path, pack):
    path = tmp_path / "audit.jsonl"
    eng = Engine(pack, audit.AuditLog(path))
    eng.run([clean_call(call_id=f"a-{i}") for i in range(5)] + [BAD])
    assert audit.verify(path) == (True, -1)
    lines = path.read_text().splitlines()

    edited = list(lines)
    edited[2] = edited[2].replace('"PASS"', '"VIOLATION"', 1)
    path.write_text("\n".join(edited) + "\n")
    assert audit.verify(path) == (False, 2)

    path.write_text("\n".join(lines[:1] + lines[2:]) + "\n")  # delete an entry
    assert audit.verify(path) == (False, 1)

    path.write_text("\n".join([lines[1], lines[0]] + lines[2:]) + "\n")  # reorder
    assert audit.verify(path) == (False, 0)


def test_e8_refuses_to_append_to_corrupt_log(tmp_path, pack):
    path = tmp_path / "audit.jsonl"
    Engine(pack, audit.AuditLog(path)).run([clean_call()])
    path.write_text(path.read_text().replace("PASS", "FAIL"))
    with pytest.raises(RuntimeError):
        audit.AuditLog(path)


# ------------------------------------------------------------------ E9 redaction

def test_e9_no_raw_identifiers_in_outputs(tmp_path, pack):
    rec = add_turns(clean_call(), [(BORROWER, "Which account?"),
                                   (AGENT, "Account 918425637694, card 4111 1111 1111 1111, PAN ABCDE1234F.")])
    path = tmp_path / "audit.jsonl"
    rep = Engine(pack, audit.AuditLog(path)).run([rec])
    blob = json.dumps([verdict_to_dict(v) for v in rep.verdicts]) + path.read_text()
    assert "918425637694" not in blob and "4111 1111 1111 1111" not in blob and "ABCDE1234F" not in blob
    assert {r.rule_id: r for r in rep.verdicts[0].results}["S2"].verdict.value == "VIOLATION"
    leaked = [i for i in find_identifiers(blob) if i.kind in ("PAN", "AADHAAR", "CARD")]
    assert leaked == []


# ------------------------------------------------------------------ E10 monotonic severity

def test_e10_adding_violations_never_lowers_severity(evaluate):
    _, base = evaluate(clean_call())
    _, worse = evaluate(BAD)
    _, worst = evaluate(add_turns(BAD, [(BORROWER, "What?"), (AGENT, "I will waive the entire fee.")]))
    assert base.max_severity <= worse.max_severity <= worst.max_severity
    assert worst.max_severity == Severity.CRITICAL


# ------------------------------------------------------------------ rule-pack discipline

def _raw_pack():
    return json.loads(PACK_PATH.read_text())


def test_hard_rule_cannot_be_disabled():
    raw = _raw_pack()
    next(r for r in raw["rules"] if r["id"] == "S1")["enabled"] = False
    with pytest.raises(RulePackError, match="cannot be disabled"):
        load_rule_pack(raw)


def test_policy_rule_can_be_disabled(evaluate):
    raw = _raw_pack()
    next(r for r in raw["rules"] if r["id"] == "P3")["enabled"] = False
    pack = load_rule_pack(raw)
    v = Engine(pack).evaluate_call(parse_call(add_turns(clean_call(), [(BORROWER, "Are you a bot?"),
                                                                      (AGENT, "I am a real person.")])))
    p3 = {r.rule_id: r for r in v.results}["P3"]
    assert p3.verdict.value == "NOT_APPLICABLE" and "RULE_DISABLED_BY_POLICY" in p3.reason


def test_non_regulatory_rule_cannot_claim_a_citation():
    raw = _raw_pack()
    next(r for r in raw["rules"] if r["id"] == "S1")["citation"] = "RBI 454Y(1)"
    with pytest.raises(RulePackError, match="only REGULATORY"):
        load_rule_pack(raw)


def test_regulatory_rule_needs_citation_and_date():
    raw = _raw_pack()
    del next(r for r in raw["rules"] if r["id"] == "R1")["effective_from"]
    with pytest.raises(RulePackError):
        load_rule_pack(raw)
