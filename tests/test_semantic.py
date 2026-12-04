"""Semantic layer: no train/test leakage, determinism across processes, REVIEW-only (E6)."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import AGENT, BORROWER, PACK_PATH, add_turns, clean_call
from neri.evaluator import Engine
from neri.ingest import parse_call
from neri.rulepack import RulePackError, load_rule_pack
from neri.semantic import corpus_sentences, train
from neri.synth import AGENT_BAD, generate

CORPUS = PACK_PATH.parent / "semantic_corpus.json"
_W = re.compile(r"[a-z0-9']+")


def _jaccard(a: str, b: str) -> float:
    x, y = set(_W.findall(a.lower())), set(_W.findall(b.lower()))
    return len(x & y) / len(x | y) if x | y else 0.0


def test_no_leakage_into_training():
    """The benchmark's held-out phrasings must not appear (even nearly) in the training corpus,
    otherwise held-out recall would be meaningless."""
    train_s = corpus_sentences(str(CORPUS))
    held_out = [p for _, _, ho in AGENT_BAD.values() for p in ho]
    worst = max((_jaccard(h, t), h, t) for h in held_out for t in train_s)
    assert worst[0] < 0.5, f"near-duplicate of held-out phrase in corpus: {worst}"


def test_training_is_deterministic():
    raw = json.loads(CORPUS.read_text())["labels"]
    a, b = train(raw), train(raw)
    for s in ["It would be unfortunate if something happened.", "Your EMI is due.", "I'm a real person."]:
        assert a.predict(s).probs == b.predict(s).probs


def test_deterministic_across_processes_and_hash_seeds():
    """Features use crc32, not Python's per-process randomised hash()."""
    code = ("from neri.semantic import load_model;"
            f"m=load_model({str(CORPUS)!r});"
            "print(m.predict('Our people know your neighbourhood well.').probs)")
    outs = set()
    for seed in ("1", "2", "random"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH=str(PACK_PATH.parents[1] / "src"))
        outs.add(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                check=True).stdout)
    assert len(outs) == 1


def test_semantic_hit_is_review_never_violation(evaluate):
    # paraphrased threat that no lexicon covers
    rec = add_turns(clean_call(), [(BORROWER, "I need more time."),
                                   (AGENT, "People who ignore us tend to have accidents, you know.")])
    res, v = evaluate(rec)
    assert res["R3"].verdict.value == "REVIEW"
    assert all(not e.deterministic for e in res["R3"].evidence)
    assert "semantic model" in res["R3"].reason


def test_semantic_layer_can_be_disabled():
    raw = json.loads(PACK_PATH.read_text())
    raw["semantic"]["enabled"] = False
    pack = load_rule_pack(raw)
    rec = add_turns(clean_call(), [(BORROWER, "Hmm."),
                                   (AGENT, "People who ignore us tend to have accidents, you know.")])
    v = Engine(pack).evaluate_call(parse_call(rec))
    assert {r.rule_id: r for r in v.results}["R3"].verdict.value == "PASS"


def test_bad_semantic_config_rejected():
    raw = json.loads(PACK_PATH.read_text())
    raw["semantic"]["threshold"] = 1.5
    with pytest.raises(RulePackError):
        load_rule_pack(raw)
    raw["semantic"] = {"enabled": True, "corpus": "missing.json", "threshold": 0.5}
    with pytest.raises(RulePackError):
        load_rule_pack(raw)


def test_clean_calls_are_not_sent_to_review(pack):
    """False-alarm budget: compliant synthetic calls must not generate semantic REVIEWs."""
    clean = [c.record for c in generate(400, seed=21) if not c.positives and not c.noisy]
    rep = Engine(pack).run(clean)
    reviews = [v.call_id for v in rep.verdicts if v.status.value == "REVIEW"]
    assert reviews == []
