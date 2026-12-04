#!/bin/sh
# End-to-end run: tests -> evaluate sample data -> verify audit chain -> benchmark.
set -eu
export PYTHONPATH="${PYTHONPATH:-src}"
BENCH_N="${BENCH_N:-10000}"

echo "== [1/4] invariant test suite"
python -m pytest -q

echo "== [2/4] evaluate data/sample_calls.json"
rm -f out/state.json  # demo run starts from empty history; real runs keep --state between batches
python -m neri.cli evaluate --calls data/sample_calls.json --out out --fresh-audit --state out/state.json

echo "== [3/4] verify tamper-evident audit log"
python -m neri.cli verify --audit out/audit.jsonl

echo "== [4/4] benchmark (${BENCH_N} synthetic calls)"
python -m neri.cli bench --n "${BENCH_N}" --seed 11 --repeats 3 --out out/bench.json > /dev/null
python - <<'PY'
import json
b = json.load(open("out/bench.json"))
print("environment:", b["environment"]["cpu"], "|", b["environment"]["logical_cores"], "cores |", b["environment"]["os"])
print("throughput:", b["throughput"])
print("isolated single-call latency ms (cache off):", b["latency_ms_isolated_single_call_semantic_cache_off"])
print("clean calls sent to REVIEW:", b["clean_calls_sent_to_review"])
for grp, q in b["quality"].items():
    print(f"{grp:>9}:", {k: (v["precision"], v["recall"]) for k, v in q.items()})
PY
echo "== done: artefacts in out/ (verdicts.json, summary.json, audit.jsonl, bench.json)"
