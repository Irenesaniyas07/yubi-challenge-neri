"""Regression tests for the findings of the pre-submission review (one test per finding)."""
import copy
import json

import pytest

from conftest import AGENT, BORROWER, PACK_PATH, add_turns, clean_call
from neri import audit
from neri.cli import main
from neri.evaluator import Engine, verdict_to_dict
from neri.ingest import IngestError, parse_call
from neri.rulepack import RulePackError, load_rule_pack
from neri.rules.timing import CrossCallStore


def _raw():
    return json.loads(PACK_PATH.read_text())


def _rule(rep, cid, rid):
    v = next(x for x in rep.verdicts if x.call_id == cid)
    return {r.rule_id: r for r in v.results}[rid]


# 1. mandatory rules cannot be removed, relabelled or weakened through config
@pytest.mark.parametrize("mutate", [
    lambda raw: raw.update(rules=[r for r in raw["rules"] if r["id"] != "S1"]),
    lambda raw: next(r for r in raw["rules"] if r["id"] == "S1").update(enforcement="CONFIGURABLE", enabled=False),
    lambda raw: next(r for r in raw["rules"] if r["id"] == "R3").update(basis="POLICY", citation=None,
                                                                         effective_from=None),
])
def test_rule_pack_cannot_bypass_mandatory_rules(mutate):
    raw = _raw()
    mutate(raw)
    with pytest.raises(RulePackError):
        load_rule_pack(raw)


# 2. cross-call history survives separate runs via --state
def test_history_persists_across_runs(pack):
    calls = [clean_call(call_id=f"h{i}", borrower_id="B9", call_start=f"2027-01-05T1{i}:00:00+05:30") for i in range(4)]
    e1 = Engine(pack)
    e1.run(calls[:3])
    state = json.loads(json.dumps(e1.history.to_json()))
    rep = Engine(pack, history=CrossCallStore.from_json(state)).run(calls[3:])
    assert _rule(rep, "h3", "R8").verdict.value == "VIOLATION"


# 3. history is scoped per lender
def test_history_is_isolated_per_lender(pack):
    calls = [clean_call(call_id=f"l{i}", borrower_id="B1", lender_id=f"L{i}",
                        call_start=f"2027-01-05T1{i}:00:00+05:30") for i in range(4)]
    rep = Engine(pack).run(calls)
    assert _rule(rep, "l3", "R8").verdict.value == "PASS"


# 4 + 11. audit log is extended, not erased; checkpoint exported and verifiable
def test_audit_log_extended_and_checkpoint_verified(tmp_path):
    calls = tmp_path / "calls.json"
    out = tmp_path / "out"
    calls.write_text(json.dumps([clean_call(call_id="a1")]))
    main(["evaluate", "--calls", str(calls), "--out", str(out)])
    cp = json.loads((out / "summary.json").read_text())["audit_checkpoint"]
    calls.write_text(json.dumps([clean_call(call_id="a2")]))
    main(["evaluate", "--calls", str(calls), "--out", str(out)])
    log = out / "audit.jsonl"
    assert len(log.read_text().splitlines()) == 2
    assert audit.verify_against(log, cp["entries"], cp["head_hash"])[0]
    lines = log.read_text().splitlines()
    log.write_text("")  # truncate everything: plain verify can't tell, the checkpoint can
    assert audit.verify(log) == (True, -1)
    assert not audit.verify_against(log, cp["entries"], cp["head_hash"])[0]


# 5. default status
def test_not_in_default_makes_regulatory_rules_not_applicable(evaluate):
    rec = clean_call(call_start="2027-01-05T21:00:00+05:30")
    rec["account"]["in_default"] = False
    res, _ = evaluate(rec)
    assert res["R1"].verdict.value == "NOT_APPLICABLE" and "NOT_IN_DEFAULT" in res["R1"].reason
    assert res["S1"].verdict.value == "PASS"  # security rules still run


def test_default_status_can_be_required():
    raw = _raw()
    raw["scope"]["require_default_status"] = True
    v = Engine(load_rule_pack(raw)).evaluate_call(parse_call(clean_call()))
    assert {r.rule_id: r for r in v.results}["R1"].verdict.value == "UNVERIFIABLE"


# 6. stop request on a low-ASR turn -> REVIEW, not VIOLATION
def test_low_confidence_stop_request_goes_to_review(pack):
    a = add_turns(clean_call(call_id="s0", borrower_id="B5"), [(BORROWER, "Stop calling me."), (AGENT, "Noted.")])
    a["turns"][-3]["asr_conf"] = 0.2
    b = clean_call(call_id="s1", borrower_id="B5", call_start="2027-01-05T11:00:00+05:30")
    rep = Engine(pack).run([a, b])
    assert _rule(rep, "s1", "P1").verdict.value == "REVIEW"


# 7. metadata evidence is structured, not buried in the reason
def test_metadata_evidence_is_exported(evaluate):
    _, v = evaluate(clean_call(call_start="2027-01-05T21:00:00+05:30"))
    r1 = next(r for r in verdict_to_dict(v)["results"] if r["rule_id"] == "R1")
    assert r1["verdict"] == "VIOLATION" and r1["metadata_evidence"] and not r1["evidence"]


# 8. malformed-but-plausible input is rejected at ingest, never crashes a rule
@pytest.mark.parametrize("patch", [
    {"consents": [{"type": "CONTACT_WINDOW", "from": "notatime", "to": "08:00"}]},
    {"events": [{"type": "PARTY_CONFIRMED", "turn_id": 1, "role": "COUSIN"}]},
    {"events": [{"type": "SOMETHING_ELSE", "turn_id": 1}]},
])
def test_malformed_fields_are_ingest_errors(patch):
    with pytest.raises(IngestError):
        parse_call(clean_call(**patch))


def test_non_finite_timestamps_rejected():
    rec = clean_call()
    rec["turns"][0]["t_end"] = float("inf")
    with pytest.raises(IngestError):
        parse_call(rec)


def test_rule_crash_becomes_unverifiable_not_batch_failure(pack, monkeypatch):
    from neri import rules
    monkeypatch.setitem(rules.REGISTRY, "R3", lambda ctx: 1 / 0)
    rep = Engine(pack).run([clean_call(call_id="x1"), clean_call(call_id="x2")])
    assert len(rep.verdicts) == 2
    assert _rule(rep, "x1", "R3").verdict.value == "UNVERIFIABLE"


# 9. every trigger is checked, not only the first
def test_second_complaint_ignored_is_a_violation(evaluate):
    rec = add_turns(clean_call(), [(BORROWER, "I want to complain."),
                                   (AGENT, "Our grievance team is at 1800 123 4567."),
                                   (BORROWER, "This is harassment, I dispute it."),
                                   (AGENT, "Anyway, please pay.")])
    res, _ = evaluate(rec)
    assert res["R9"].verdict.value == "VIOLATION"


def test_language_switch_midcall(evaluate):
    rec = add_turns(clean_call(), [(BORROWER, "Please speak in Hindi."), (AGENT, "Ji."),
                                   (BORROWER, "Actually, speak in English."), (AGENT, "Sure.")])
    for t in rec["turns"]:
        t["lang"] = "en"
    rec["turns"][7]["lang"] = "hi"   # "Ji." answers the Hindi request
    res, _ = evaluate(rec)
    assert res["P4"].verdict.value == "PASS"
    rec["turns"][9]["lang"] = "hi"   # "Sure." after the switch back to English
    res, _ = evaluate(rec)
    assert res["P4"].verdict.value == "VIOLATION"


# 10. conflicting versions of one call id: resolution independent of input order
def test_conflict_resolution_is_order_independent(pack):
    x, y = clean_call(call_id="dup"), clean_call(call_id="dup", borrower_id="Bz")
    a = [verdict_to_dict(v) for v in Engine(pack).run([x, y]).verdicts]
    b = [verdict_to_dict(v) for v in Engine(pack).run([y, x]).verdicts]
    assert a == b


# ---------------------------------------------------------------- second review

@pytest.mark.parametrize("mutate", [
    lambda R: R["R1"].update(lender_types=["OTHER_BANK"]),
    lambda R: R["R1"].update(effective_from="2099-01-01"),
    lambda R: R["S1"].update(severity="LOW"),
    lambda R: R["S1"].update(directions=["INBOUND"]),
    lambda R: R["R8"]["params"].update(max_per_24h=10000),
    lambda R: R["R1"]["params"].update(end="21:00"),
    lambda R: R["S3"]["params"].update(closure_allowed=True),
    lambda R: R["P1"]["params"].update(suppression_days=0),
])
def test_rule_pack_cannot_weaken_scope_severity_or_bounds(mutate):
    raw = _raw()
    mutate({r["id"]: r for r in raw["rules"]})
    with pytest.raises(RulePackError):
        load_rule_pack(raw)


def test_rule_pack_may_tighten_within_bounds():
    raw = _raw()
    R = {r["id"]: r for r in raw["rules"]}
    R["R1"]["params"].update(start="09:00", end="18:00")
    R["R8"]["params"].update(max_per_24h=2)
    R["S1"]["severity"] = "CRITICAL"
    load_rule_pack(raw)


def test_global_asr_threshold_cannot_disable_fail_closed():
    raw = _raw()
    raw["min_asr_conf"] = 0.0
    with pytest.raises(RulePackError):
        load_rule_pack(raw)


def test_replay_across_runs_is_idempotent(pack):
    call = clean_call(call_id="same")
    state = None
    for _ in range(5):
        eng = Engine(pack, history=CrossCallStore.from_json(state) if state else None)
        rep = eng.run([call])
        state = json.loads(json.dumps(eng.history.to_json()))
    assert rep.verdicts == [] and rep.duplicates_skipped == 1
    assert len(state["outbound"]) == 1 and len(next(iter(state["outbound"].values()))) == 1


def test_changed_content_in_later_run_is_a_conflict(pack):
    eng = Engine(pack)
    eng.run([clean_call(call_id="c")])
    rep = Engine(pack, history=CrossCallStore.from_json(eng.history.to_json())).run(
        [clean_call(call_id="c", borrower_id="Bx")])
    assert rep.verdicts == [] and rep.conflicts == ["c"]


def test_missing_lender_id_makes_history_rules_unverifiable(evaluate):
    res, _ = evaluate(clean_call(lender_id=""))
    assert res["R8"].verdict.value == "UNVERIFIABLE" and res["P1"].verdict.value == "UNVERIFIABLE"


# ---------------------------------------------------------------- configuration integrity + crash safety

def test_core_lexicon_phrases_cannot_be_removed():
    raw = _raw()
    raw["lexicons"]["threat_deterministic"] = ["zzzz"]
    with pytest.raises(RulePackError, match="core"):
        load_rule_pack(raw)


def test_lexicons_can_be_extended():
    raw = _raw()
    raw["lexicons"]["threat_deterministic"].append("nee veetuku varuvom")
    load_rule_pack(raw)


def test_regulator_timezone_is_fixed():
    raw = _raw()
    raw["regulator_tz"] = "UTC"
    with pytest.raises(RulePackError):
        load_rule_pack(raw)


def test_semantic_threshold_cannot_switch_the_model_off():
    raw = _raw()
    raw["semantic"]["threshold"] = 0.999
    with pytest.raises(RulePackError):
        load_rule_pack(raw)


def _calls(n):
    return [clean_call(call_id=f"k{i}", borrower_id="BK", call_start=f"2027-01-05T1{i}:00:00+05:30") for i in range(n)]


def test_crash_after_audit_before_state_is_recovered(tmp_path):
    """Run 1 writes the audit log but 'crashes' before saving state. Run 2 over the same batch must not
    re-process anything, must not duplicate audit records, and must still know the call history."""
    out, state = tmp_path / "out", tmp_path / "state.json"
    out.mkdir()
    pack = load_rule_pack(PACK_PATH)
    Engine(pack, audit.AuditLog(out / "audit.jsonl")).run(_calls(3))  # no state written: the crash
    batch = tmp_path / "calls.json"
    batch.write_text(json.dumps(_calls(4)))
    main(["evaluate", "--calls", str(batch), "--out", str(out), "--state", str(state)])
    summ = json.loads((out / "summary.json").read_text())
    assert summ["recovered_from_audit_log"] == 3
    assert summ["verdicts_out"] == 1 and summ["duplicates_skipped"] == 3   # only the new call is evaluated
    assert len((out / "audit.jsonl").read_text().splitlines()) == 4         # no duplicate audit records
    last = [json.loads(l)["record"] for l in (out / "audit.jsonl").read_text().splitlines()][-1]
    r8 = next(r for r in last["results"] if r["rule_id"] == "R8")
    assert r8["verdict"] == "VIOLATION"                                     # history survived the crash
    assert json.loads(state.read_text())["audit_entries"] == 4


def test_state_file_is_replaced_atomically(tmp_path):
    out, state = tmp_path / "out", tmp_path / "state.json"
    batch = tmp_path / "calls.json"
    batch.write_text(json.dumps(_calls(2)))
    main(["evaluate", "--calls", str(batch), "--out", str(out), "--state", str(state)])
    assert state.exists() and not (tmp_path / "state.json.tmp").exists()
