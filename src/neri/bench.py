"""Quantitative benchmark: detection quality against synthetic ground truth + latency/throughput.

Quality is reported separately for `seen` and `held_out` phrasings. Recall on held-out
phrasings is the honest generalisation number for a lexicon-based detector.
"""
from __future__ import annotations

import platform
import statistics
import time
from collections import defaultdict

from .evaluator import Engine
from .ingest import parse_call
from .rulepack import load_rule_pack
from .synth import generate


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))
    return xs[k]


def run_bench(n: int, seed: int, pack_path: str) -> dict:
    pack = load_rule_pack(pack_path)
    data = generate(n, seed)
    by_id = {d.record["call_id"]: d for d in data}

    # 1) end-to-end batch throughput (ingest + evaluate + cross-call), no audit I/O
    eng = Engine(pack)
    t0 = time.perf_counter()
    rep = eng.run([d.record for d in data])
    wall = time.perf_counter() - t0

    # 2) per-call evaluation latency (single-call path, history already warm)
    calls = [parse_call(d.record) for d in data[: min(n, 5000)]]
    lat = []
    for c in calls:
        s = time.perf_counter_ns()
        eng.evaluate_call(c)
        lat.append((time.perf_counter_ns() - s) / 1e6)

    # 3) detection quality. "flagged" = VIOLATION or REVIEW. Noisy (low-ASR) calls excluded.
    rule_ids = [r.id for r in pack.rules]
    cm = {grp: defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0}) for grp in ("seen", "held_out")}
    noisy_unverifiable = noisy_total = 0
    for v in rep.verdicts:
        lab = by_id[v.call_id]
        if lab.noisy:
            noisy_total += 1
            noisy_unverifiable += v.status.value in ("UNVERIFIABLE", "VIOLATION", "REVIEW")
            continue
        grp = "held_out" if lab.held_out else "seen"
        for r in v.results:
            flagged = r.verdict.value in ("VIOLATION", "REVIEW")
            truth = r.rule_id in lab.positives
            c = cm[grp][r.rule_id]
            if flagged and truth:
                c["tp"] += 1
            elif flagged and not truth:
                c["fp"] += 1
            elif truth:
                c["fn"] += 1

    def prf(c):
        p = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else None
        r = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else None
        return {**c, "precision": None if p is None else round(p, 4), "recall": None if r is None else round(r, 4)}

    quality = {grp: {rid: prf(cm[grp][rid]) for rid in rule_ids if sum(cm[grp][rid].values())}
               for grp in cm}

    return {
        "environment": {"python": platform.python_version(), "machine": platform.machine(),
                        "processor_count_note": "single process, single thread", "seed": seed, "n_calls": n,
                        "rule_pack": pack.version},
        "throughput": {"calls": n, "wall_s": round(wall, 3), "calls_per_s": round(n / wall, 1),
                       "calls_per_day_capacity": int(n / wall * 86400),
                       "headroom_vs_100k_per_day": round(n / wall * 86400 / 100_000, 1)},
        "latency_ms_per_call": {"p50": round(_pct(lat, 0.5), 3), "p95": round(_pct(lat, 0.95), 3),
                                "p99": round(_pct(lat, 0.99), 3), "max": round(max(lat), 3),
                                "mean": round(statistics.fmean(lat), 3), "samples": len(lat)},
        "totality": {"unique_calls": rep.unique_calls, "verdicts_out": len(rep.verdicts),
                     "ok": rep.unique_calls == len(rep.verdicts)},
        "low_asr_calls_not_passed": f"{noisy_unverifiable}/{noisy_total}",
        "quality": quality,
    }
