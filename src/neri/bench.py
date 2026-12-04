"""Reproducible benchmark: detection quality against synthetic ground truth, throughput, latency.

What is timed (stated in the output so nobody has to guess):
- throughput: Engine.run() on pre-generated records = validation + hashing + dedupe + sort
  + all 17 rules + semantic model + cross-call state. Data generation is NOT timed.
  Repeated `repeats` times with a fresh engine and a cold semantic cache each time.
- throughput_with_audit: one extra run that also writes the hash-chained audit log to disk.
- latency: per-call evaluate_call() with the semantic cache OFF (worst case).

Quality is reported for `seen` phrasings (internal consistency only: the generator shares
the lexicons) and `held_out` paraphrases (never in any lexicon or in the semantic corpus).
"""
from __future__ import annotations

import os
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from .audit import AuditLog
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


def _cpu_model() -> str:
    try:
        if sys.platform == "darwin":
            return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True,
                                  text=True, timeout=5).stdout.strip() or platform.machine()
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine()


def _ram_gb() -> float | None:
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (ValueError, OSError, AttributeError):
        return None


def _peak_rss_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / 2**20 if sys.platform == "darwin" else r / 1024, 1)  # bytes on macOS, KiB on Linux


def _cold(pack) -> None:
    if pack.semantic is not None:
        pack.semantic._cache.clear()


def run_bench(n: int, seed: int, pack_path: str, repeats: int = 3, semantic: bool = True) -> dict:
    import json as _json
    from .semantic import load_model
    raw_pack = _json.loads(Path(pack_path).read_text(encoding="utf-8"))
    if not semantic:
        raw_pack.setdefault("semantic", {})["enabled"] = False
    load_model.cache_clear()
    t_load = time.perf_counter()
    pack = load_rule_pack(raw_pack, base_dir=Path(pack_path).resolve().parent)
    load_s = time.perf_counter() - t_load
    data = generate(n, seed)
    records = [d.record for d in data]
    by_id = {d.record["call_id"]: d for d in data}

    # 1) throughput, repeated
    walls, rep, hit_rate = [], None, None
    for _ in range(max(1, repeats)):
        _cold(pack)
        if pack.semantic is not None:
            pack.semantic.hits = pack.semantic.misses = 0
        eng = Engine(pack)
        t0 = time.perf_counter()
        rep = eng.run(records)
        walls.append(time.perf_counter() - t0)
        if pack.semantic is not None:
            tot = pack.semantic.hits + pack.semantic.misses
            hit_rate = round(pack.semantic.hits / tot, 4) if tot else None
    n_calls = rep.unique_calls

    # 2) one run including audit-log disk writes
    _cold(pack)
    with tempfile.TemporaryDirectory() as td:
        eng = Engine(pack, AuditLog(Path(td) / "audit.jsonl"))
        t0 = time.perf_counter()
        eng.run(records)
        wall_audit = time.perf_counter() - t0

    # 3) isolated single-call latency (evaluate_call only, warm history, semantic cache off)
    if pack.semantic is not None:
        pack.semantic.cache_enabled = False
        _cold(pack)
    lat_eng = Engine(pack)
    calls = [parse_call(r) for r in records[: min(len(records), 5000)]]
    lat = []
    for c in calls:
        s = time.perf_counter_ns()
        lat_eng.evaluate_call(c)
        lat.append((time.perf_counter_ns() - s) / 1e6)
    if pack.semantic is not None:
        pack.semantic.cache_enabled = True

    # 4) detection quality. "flagged" = VIOLATION or REVIEW. Low-ASR calls excluded (they must not pass).
    rule_ids = [r.id for r in pack.rules]
    cm = {grp: defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0}) for grp in ("seen", "held_out")}
    noisy_not_passed = noisy_total = 0
    for v in rep.verdicts:
        lab = by_id[v.call_id]
        if lab.noisy:
            noisy_total += 1
            noisy_not_passed += v.status.value != "PASS"
            continue
        grp = "held_out" if lab.held_out else "seen"
        for r in v.results:
            flagged = r.verdict.value in ("VIOLATION", "REVIEW")
            truth = r.rule_id in lab.positives
            c = cm[grp][r.rule_id]
            if flagged and truth:
                c["tp"] += 1
            elif flagged:
                c["fp"] += 1
            elif truth:
                c["fn"] += 1

    def prf(c):
        p = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else None
        r = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else None
        return {**c, "precision": None if p is None else round(p, 4), "recall": None if r is None else round(r, 4)}

    quality = {grp: {rid: prf(cm[grp][rid]) for rid in rule_ids if sum(cm[grp][rid].values())} for grp in cm}
    not_scored = [rid for rid in rule_ids if not any(rid in q for q in quality.values())]
    clean = [v for v in rep.verdicts if not by_id[v.call_id].positives and not by_id[v.call_id].noisy]
    med = statistics.median(walls)

    return {
        "command": f"python -m neri.cli bench --n {n} --seed {seed} --repeats {repeats}"
                   + ("" if semantic else " --no-semantic"),
        "environment": {
            "cpu": _cpu_model(), "logical_cores": os.cpu_count(), "ram_gb": _ram_gb(),
            "os": platform.platform(), "python": platform.python_version(),
            "execution": "single process, single thread", "rule_pack": pack.version,
            "semantic_layer": None if pack.semantic is None else
            {"corpus": pack.semantic.version, "threshold": pack.semantic_threshold},
        },
        "what_is_timed": "Engine.run on pre-generated records: validation, hashing, dedupe, sort, "
                         "17 rules, semantic model, cross-call state. Generation not timed. "
                         "Cold semantic cache per repeat.",
        "throughput": {
            "calls": n_calls, "repeats": len(walls),
            "wall_s": {"median": round(med, 3), "min": round(min(walls), 3), "max": round(max(walls), 3)},
            "calls_per_s_median": round(n_calls / med, 1),
            "calls_per_day_capacity": int(n_calls / med * 86400),
            "headroom_vs_100k_per_day": round(n_calls / med * 86400 / 100_000, 1),
            "calls_per_s_with_audit_writes": round(n_calls / wall_audit, 1),
            "semantic_cache_hit_rate": hit_rate,
            "startup_s_rule_pack_and_model_training": round(load_s, 3),
        },
        "latency_ms_isolated_single_call_semantic_cache_off": {
            "p50": round(_pct(lat, 0.5), 3), "p95": round(_pct(lat, 0.95), 3), "p99": round(_pct(lat, 0.99), 3),
            "max": round(max(lat), 3), "mean": round(statistics.fmean(lat), 3), "samples": len(lat)},
        "peak_rss_mb": _peak_rss_mb(),
        "totality": {"unique_calls": rep.unique_calls, "verdicts_out": len(rep.verdicts),
                     "ok": rep.unique_calls == len(rep.verdicts)},
        "low_asr_calls_not_passed": f"{noisy_not_passed}/{noisy_total}",
        "clean_calls_sent_to_review": f"{sum(v.status.value == 'REVIEW' for v in clean)}/{len(clean)}",
        "not_scored_rules": {rid: "no synthetic positives generated" for rid in not_scored},
        "quality": quality,
    }


def render_markdown(b: dict, baseline: dict | None = None) -> str:
    env, th, lat = b["environment"], b["throughput"], b["latency_ms_isolated_single_call_semantic_cache_off"]
    out = [
        "# Benchmark results",
        "",
        "Generated by `scripts/render_benchmarks.py` from the JSON that `neri.cli bench` writes. Do not edit by hand.",
        "",
        f"**Command:** `{b['command']}`  ",
        f"**Environment:** {env['cpu']}, {env['logical_cores']} logical cores, {env['ram_gb']} GB RAM, "
        f"{env['os']}, Python {env['python']}, {env['execution']}  ",
        f"**Rule pack:** {env['rule_pack']} · **Semantic layer:** {env['semantic_layer']}  ",
        f"**What is timed:** {b['what_is_timed']}",
        "",
        "## Performance",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Calls | {th['calls']:,} ({th['repeats']} repeats) |",
        f"| Wall time median (min–max) | {th['wall_s']['median']} s ({th['wall_s']['min']}–{th['wall_s']['max']}) |",
        f"| Throughput (median) | {th['calls_per_s_median']:,} calls/s ≈ {th['calls_per_day_capacity']:,}/day |",
        f"| Throughput incl. audit-log disk writes | {th['calls_per_s_with_audit_writes']:,} calls/s |",
        f"| Semantic prediction cache hit rate during throughput run | {th['semantic_cache_hit_rate']} |",
        f"| Startup: rule pack + model training (not in throughput) | {th['startup_s_rule_pack_and_model_training']} s |",
        f"| Isolated single-call latency p50 / p95 / p99 / max (cache off) | {lat['p50']} / {lat['p95']} / {lat['p99']} / {lat['max']} ms |",
        f"| Peak memory (RSS) | {b['peak_rss_mb']} MB |",
        f"| Totality (unique calls = verdicts) | {b['totality']['ok']} |",
        f"| Low-ASR calls not passed | {b['low_asr_calls_not_passed']} |",
        f"| Clean calls sent to REVIEW | {b['clean_calls_sent_to_review']} |",
        "",
        "A batch benchmark shows compute headroom; it does not prove behaviour under bursty production load. "
        "Synthetic calls reuse scripted sentences, so the semantic cache hit rate above is higher than real "
        "transcripts would give. Worst case (no cache hits) the per-call cost is the isolated latency: about "
        f"{round(1000 / lat['p50']):,} calls/s on one core at the p50.",
        "",
        "## Detection quality (flagged = VIOLATION or REVIEW)",
        "",
    ]
    for grp, title in (("seen", "Seen phrasings: internal consistency only (generator shares the lexicons)"),
                       ("held_out", "Held-out paraphrases: not in any lexicon or in the semantic corpus")):
        out += [f"### {title}", "", "| Rule | TP | FP | FN | Precision | Recall |", "|---|---|---|---|---|---|"]
        for rid, c in b["quality"][grp].items():
            out.append(f"| {rid} | {c['tp']} | {c['fp']} | {c['fn']} | {c['precision']} | {c['recall']} |")
        out.append("")
    if baseline is not None:
        out += [f"### Held-out recall without the semantic layer (`{baseline['command']}`)", "",
                "| Rule | Lexicons only | With semantic REVIEW |", "|---|---|---|"]
        for rid, c in b["quality"]["held_out"].items():
            base = baseline["quality"]["held_out"].get(rid, {})
            if base.get("recall") != c["recall"]:
                out.append(f"| {rid} | {base.get('recall')} | {c['recall']} |")
        out.append("")
    if b["not_scored_rules"]:
        out += ["**Not scored:** " + ", ".join(f"{k} ({v})" for k, v in b["not_scored_rules"].items())
                + ". Covered by unit tests instead.", ""]
    out += ["**Labelling:** ground truth comes from the generator, which records which violation it injected "
            "into each call; R8/P1 labels come from an independent brute-force oracle. One author wrote the "
            "lexicons, the semantic corpus and the held-out paraphrases, so held-out numbers are optimistic. "
            "`tests/test_semantic.py::test_no_leakage_into_training` guards against near-duplicate leakage.", ""]
    return "\n".join(out)
