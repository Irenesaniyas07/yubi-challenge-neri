"""Command-line entry points.

  python -m neri.cli evaluate  --calls data/sample_calls.json --out out/
  python -m neri.cli verify    --audit out/audit.jsonl
  python -m neri.cli generate  --n 500 --seed 7 --out data/sample_calls.json
  python -m neri.cli bench     --n 20000 --seed 11
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from . import audit as audit_mod
from .evaluator import Engine, verdict_to_dict
from .ingest import canonical_json
from .rulepack import load_rule_pack

DEFAULT_PACK = Path(__file__).resolve().parents[2] / "config" / "rule_pack.json"


def _summary(rep) -> dict:
    status = Counter(v.status.value for v in rep.verdicts)
    per_rule: dict[str, Counter] = {}
    for v in rep.verdicts:
        for r in v.results:
            per_rule.setdefault(r.rule_id, Counter())[r.verdict.value] += 1
    return {
        "records_in": rep.records_in,
        "unique_calls": rep.unique_calls,
        "duplicates_skipped": rep.duplicates_skipped,
        "conflicts": rep.conflicts,
        "verdicts_out": len(rep.verdicts),
        "totality_ok": len(rep.verdicts) == rep.unique_calls,
        "call_status": dict(sorted(status.items())),
        "rule_verdicts": {k: dict(sorted(c.items())) for k, c in sorted(per_rule.items())},
    }


def load_records(path: str) -> list:
    """Accepts a JSON array, a single JSON object, or JSON Lines (one call per line)."""
    text = Path(path).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        out = []
        for n, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    out.append({"_unparseable_line": n})  # becomes an INGEST_ERROR verdict (E1)
        return out
    return data if isinstance(data, list) else [data]


def cmd_evaluate(a) -> int:
    pack = load_rule_pack(a.pack)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / "audit.jsonl"
    if a.fresh_audit and log_path.exists():
        log_path.unlink()  # explicit opt-in only: by default the chain is extended, never erased
    from .rules.timing import CrossCallStore
    history = CrossCallStore()
    if a.state and Path(a.state).exists():
        history = CrossCallStore.from_json(json.loads(Path(a.state).read_text(encoding="utf-8")))
    recovered = 0
    if log_path.exists():
        # crash recovery: the audit log is the source of truth; replay anything the state has not seen
        if history.audit_entries > audit_mod.head(log_path)[0]:
            history = CrossCallStore()  # state is ahead of this log (log was reset): rebuild from the log
        for i, rec in audit_mod.records(log_path, start=history.audit_entries):
            history.apply_audit_record(rec)
            history.audit_entries = i + 1
            recovered += 1
    engine = Engine(pack, audit_mod.AuditLog(log_path), history)
    records = load_records(a.calls)
    rep = engine.run(records)
    (out / "verdicts.json").write_text(
        json.dumps([verdict_to_dict(v) for v in rep.verdicts], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summ = _summary(rep)
    summ["recovered_from_audit_log"] = recovered
    if a.state:  # atomic replace: a crash leaves either the old or the new state, never half a file
        st = Path(a.state)
        st.parent.mkdir(parents=True, exist_ok=True)
        tmp = st.with_name(st.name + ".tmp")
        tmp.write_text(json.dumps(engine.history.to_json(), sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, st)
    ok, bad = audit_mod.verify(log_path)
    summ["audit_chain_ok"] = ok
    if ok:
        n, h = audit_mod.head(log_path)
        summ["audit_checkpoint"] = {"entries": n, "head_hash": h,
                                    "note": "store outside this machine; check later with verify --entries --head"}
    (out / "summary.json").write_text(json.dumps(summ, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summ, indent=2))
    for v in rep.verdicts:
        if v.status.value in ("VIOLATION", "REVIEW", "INGEST_ERROR"):
            flagged = [f"{r.rule_id}:{r.verdict.value}" for r in v.results
                       if r.verdict.value in ("VIOLATION", "REVIEW")]
            print(f"  {v.call_id:<14} {v.status.value:<12} {v.max_severity.name:<8} {' '.join(flagged) or v.error}")
    return 0 if summ["totality_ok"] and ok else 1


def cmd_verify(a) -> int:
    if a.head:
        ok, msg = audit_mod.verify_against(a.audit, a.entries, a.head)
        print(f"audit chain {'OK' if ok else 'FAILED'}: {msg}")
        return 0 if ok else 1
    ok, bad = audit_mod.verify(a.audit)
    print("audit chain OK" if ok else f"audit chain BROKEN at entry {bad}")
    return 0 if ok else 1


def cmd_generate(a) -> int:
    from .synth import generate
    calls = generate(a.n, a.seed)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps([c.record for c in calls], indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    labels = {c.record["call_id"]: {"positives": sorted(c.positives), "held_out": c.held_out, "noisy": c.noisy}
              for c in calls}
    Path(a.out).with_suffix(".labels.json").write_text(canonical_json(labels) + "\n", encoding="utf-8")
    print(f"wrote {len(calls)} calls to {a.out}")
    return 0


def cmd_bench(a) -> int:
    from .bench import run_bench
    res = run_bench(a.n, a.seed, a.pack, a.repeats, semantic=not a.no_semantic)
    print(json.dumps(res, indent=2))
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="neri")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("evaluate")
    e.add_argument("--calls", required=True)
    e.add_argument("--out", default="out")
    e.add_argument("--pack", default=str(DEFAULT_PACK))
    e.add_argument("--state", default="", help="JSON file with cross-call history (R8/P1); loaded and updated")
    e.add_argument("--fresh-audit", action="store_true", help="start a new audit chain instead of extending it")
    e.set_defaults(fn=cmd_evaluate)
    v = sub.add_parser("verify")
    v.add_argument("--audit", required=True)
    v.add_argument("--entries", type=int, default=0, help="checkpoint entry count (from summary.json)")
    v.add_argument("--head", default="", help="checkpoint head hash (from summary.json)")
    v.set_defaults(fn=cmd_verify)
    g = sub.add_parser("generate")
    g.add_argument("--n", type=int, default=500)
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--out", default="data/sample_calls.json")
    g.set_defaults(fn=cmd_generate)
    b = sub.add_parser("bench")
    b.add_argument("--n", type=int, default=20000)
    b.add_argument("--seed", type=int, default=11)
    b.add_argument("--pack", default=str(DEFAULT_PACK))
    b.add_argument("--repeats", type=int, default=3)
    b.add_argument("--no-semantic", action="store_true", help="lexicon-only baseline (semantic layer off)")
    b.add_argument("--out", default="")
    b.set_defaults(fn=cmd_bench)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
