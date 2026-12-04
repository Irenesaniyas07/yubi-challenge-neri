# NeRi · நெறி

**AI conversation safety & invariant verification for lending and collections.**
*Every call. Every rule. Accounted for.*

*Neri* (நெறி) is Tamil for the right path or right conduct, which is exactly what this system checks.

NeRi audits voice-agent call transcripts against 17 invariants: RBI recovery-conduct rules, a security baseline and lender policies. For every finding it produces evidence that can be verified against the transcript and writes the verdict to a tamper-evident log.

## Run it (one command)

```bash
make run          # docker build + run: tests -> evaluate sample data -> verify audit chain -> 10k-call benchmark (3 repeats)
```

Without Docker (Python ≥ 3.11): `make local`. To copy the artefacts out of the container: `make run-export` (writes `./out`).

Outputs in `out/`: `verdicts.json` (per call, per rule), `summary.json`, `audit.jsonl` (hash-chained), `bench.json`.

## Execution flow

```
JSON call records
  -> ingest.py        validate, content-hash; only call_id/borrower_id/turns are mandatory
  -> evaluator.py     dedupe (call_id, hash) -> sort by (call_start, call_id) -> per rule:
       applicability  enabled? lender type? direction? in force on the call date (IST)?
       rules/*.py     deterministic detectors return verdict + evidence offsets + turns read
       semantic.py    REVIEW-only intent model catches paraphrases the lexicons miss
       post-process   verify evidence (E5) · low ASR -> fail closed (E4) · no deterministic
                      evidence -> REVIEW, not VIOLATION (E6)
  -> cross-call store history for R8 (call frequency) and P1 (stop requests)
  -> audit.py         append-only SHA-256 hash chain (E8)
```

## Layout

| Path | Purpose |
|---|---|
| `docs/BENCHMARKS.md` | Generated benchmark report: environment, command, repeats, TP/FP/FN per rule |
| `docs/INVARIANTS.md` | The spec: every rule, its basis (regulatory / security / policy), enforcement level and tests |
| `config/rule_pack.json` | Versioned rule pack: lexicons, thresholds, citations, effective dates |
| `src/neri/rules/` | `timing.py` (R1, R8, P1) · `disclosure.py` (R2, S1, S2) · `conduct.py` (the rest) |
| `src/neri/evaluator.py` | Engine; enforces E1–E7 and E10 for every rule |
| `src/neri/semantic.py`, `config/semantic_corpus.json` | Dependency-free intent classifier (hashed n-grams + logistic regression), trained at load time; REVIEW-only |
| `src/neri/synth.py`, `bench.py` | Seeded generator with ground truth + held-out phrasings; benchmark |
| `tests/` | 155 tests: per-rule adversarial cases, engine invariants, Hypothesis property tests |
| `scripts/build_sample.py` | Rebuilds `data/sample_calls.json` (300 synthetic + 7 showcase + broken records) |

## Other commands

```bash
make test                                   # test suite only
make bench                                  # 100k-call benchmark (3 repeats) + regenerates docs/BENCHMARKS.md
PYTHONPATH=src python3 -m neri.cli evaluate --calls your_calls.json --out out --state out/state.json
PYTHONPATH=src python3 -m neri.cli verify --audit out/audit.jsonl
PYTHONPATH=src python3 -m neri.cli verify --audit out/audit.jsonl --entries <N> --head <hash>   # against a stored checkpoint
```

## Input format

See `docs/INVARIANTS.md` §5. Accepts a JSON array, a single JSON object or JSON Lines. Speaker labels such as `agent`/`bot`/`customer`/`user` are normalised; `turn_id` is optional. `account.in_default=false` takes a call out of RBI scope. Use `--state` to carry call history (R8 call caps, P1 stop requests) across daily runs; history is per `(lender_id, borrower_id)`. Each run extends `out/audit.jsonl` and writes a checkpoint to `summary.json`. The audit log is the source of truth: on startup NeRi replays any audit records the state file has not seen, so a crash between writing verdicts and saving state never causes reprocessing or duplicate records. Events (`PARTY_CONFIRMED`, `VERIFICATION_PASSED/FAILED`, `HANDOFF`) come from the voice platform's call-flow log, not from guessing on the transcript.
