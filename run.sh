#!/bin/sh
# End-to-end run: tests -> evaluate sample data -> verify audit chain -> benchmark.
set -eu
export PYTHONPATH="${PYTHONPATH:-src}"
BENCH_N="${BENCH_N:-20000}"

echo "== [1/4] invariant test suite"
python -m pytest -q

echo "== [2/4] evaluate data/sample_calls.json"
python -m neri.cli evaluate --calls data/sample_calls.json --out out

echo "== [3/4] verify tamper-evident audit log"
python -m neri.cli verify --audit out/audit.jsonl

echo "== [4/4] benchmark (${BENCH_N} synthetic calls)"
python -m neri.cli bench --n "${BENCH_N}" --seed 11 --out out/bench.json > /dev/null
python - <<'PY'
import json
b = json.load(open("out/bench.json"))
print("throughput:", b["throughput"])
print("latency_ms:", b["latency_ms_per_call"])
for grp, q in b["quality"].items():
    print(f"{grp:>9}:", {k: (v["precision"], v["recall"]) for k, v in q.items()})
PY
echo "== done: artefacts in out/ (verdicts.json, summary.json, audit.jsonl, bench.json)"
