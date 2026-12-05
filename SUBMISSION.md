# Problem 4 – AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Irene Saniya
**Institution & Roll Identifier:** VIT Vellore | 23BAI0222
**GitHub Repository Link:** https://github.com/Irenesaniyas07/yubi-challenge-neri
**Target Commit Hash:** `b0074c0` (code freeze; the next commit only records this line)

## 1. Problem Definition
Audit voice-agent calls, scoped to **recovery calls by commercial banks** (not SFB, Payments, RRB or LAB) to **borrowers in default**, under RBI/2026-27/223 (effective 1 Jan 2027). The input feed is contracted to hold only defaulted accounts; `in_default=false` removes a call from scope. Treating an AI agent as a "recovery agent" is my interpretation.

## 2. Solution Approach
1. Input: transcripts plus call-flow events (verification, handoff).
2. NeRi evaluates **17 call-level rules**: R1–R9 (RBI-based), S1–S4 (security baseline), P1–P4 (lender policy). Each gets `PASS / VIOLATION / REVIEW / UNVERIFIABLE / NOT_APPLICABLE`.
3. Each finding carries verifiable evidence: span offsets plus SHA-256, or the metadata it rests on.
4. Output is status, severity and routing metadata; queues and alerts are downstream.

**Trade-offs:** deterministic rules decide VIOLATION; a semantic model catches paraphrases but only raises REVIEW. R5, R6, R9 and R7's callback workflow are marked *derived* controls, not verbatim RBI mandates.

## 3. User Interface
None by design: CLI/JSON output for a compliance pipeline.

## 4. System Architecture & Technical Approach
Call status: VIOLATION > REVIEW > UNVERIFIABLE > PASS; if nothing applies, `NO_APPLICABLE_RULES`, never PASS.

- **Ingest:** strict validation, speaker aliases, JSON/JSONL; missing data fails one rule closed. A code manifest and core lexicons stop config weakening any rule; parameters tune within bounds.
- **Rules:** event ordering, amount extraction, Luhn/Verhoeff format checks, clause-scoped negation.
- **Semantic stage:** hashed n-grams + softmax regression trained at load; crc32 features and seeded SGD keep it deterministic; threshold fixed before benchmarking.
- **Cross-call state:** keyed by `(lender_id, borrower_id)`, persisted with an idempotency ledger and rebuilt from the audit log after a crash; input sorted by `(call_start, call_id)`.
- **Stack:** standard-library Python + `tzdata`; hash- and digest-pinned.

## 5. Invariants, Concurrency & Edge Conditions
Engineering invariants, tested across the system (map in `docs/INVARIANTS.md` §8):
- **E1** one verdict per unique call, even if a rule crashes · **E2** replays skipped, across runs too; conflicts resolved order-independently
- **E3** byte-identical output under shuffled input · **E4** missing fields, low ASR or empty transcript → `UNVERIFIABLE`
- **E5** evidence re-verifies · **E6** heuristic/ML-only evidence reaches REVIEW, never VIOLATION
- **E7** rules applied by call date in IST · **E8** hash chain detects edits, deletions, reordering; runs extend it and export a checkpoint that detects truncation
- **E9** no raw PAN/Aadhaar/card/account numbers in outputs (quotes redacted, spans hashed) · **E10** adding a violation never lowers severity

**PASS means no applicable check fired, not proof of safety.** **Adversarial cases:** time-zone boundaries, relatives answering, conditional threats, prompt injection, replay, crashes, malformed input, Hypothesis junk. **155 tests pass.**

## 6. Empirical Benchmarks
`make bench` (104,938 synthetic calls, seed 11, 3 repeats; generation untimed). Xeon 2.3 GHz, 2 cores, 7.8 GB, Linux, Python 3.13, single thread. Full TP/FP/FN tables: `docs/BENCHMARKS.md`.

| Metric | Result |
|---|---|
| Throughput, median of 3 (range 100–107 s) | **1,049 calls/s**; 996 with audit writes |
| Isolated latency p50 / p95 / p99 (cache off) | 3.0 / 5.6 / 7.3 ms (≈334 calls/s per core from the median, a separate measurement path) |
| Peak memory | 1.6 GB (whole batch in memory) |
| Held-out recall, lexicons only (`--no-semantic`) | R3 0.00 · R4 0.26 · S3 0.00 · S4 0.00 · P3 0.10 |
| Held-out recall, + semantic REVIEW | R3 **1.00** · R4 **1.00** · S3 **0.67** · S4 **1.00** · P3 0.10 |
| Clean calls sent to REVIEW | **0 / 50,673** |
| Low-ASR calls passed | 0 / 3,172 |

Seen phrasings (1.00 on 15 rules; S3 precision 0.86) only show consistency. Held-out numbers are optimistic: one author wrote corpus and paraphrases.

## 7. Trade-Off Analysis & Scalability Limits
- **Batch ordering:** order independence needs a batch window and costs 1.6 GB per 100k calls.
- **Trust boundary:** events are trusted as given and IDs must be pseudonymous; production needs signed events and WORM audit storage.

**At 10×** compute is fine; bottlenecks are memory, the cross-call store and the single audit writer. **Remediation:** stream in windows partitioned by `borrower_id` (keyed Kafka topics) with state in RocksDB/Redis; per-partition audit chains with a Merkle root anchored every minute.

## 8. AI Assistance Audit Log
**Tool:** Claude (Opus 5.5). Full log with ten entries (entry 8 found by me; 9–10 from independent reviews I commissioned): `docs/AI_AUDIT_LOG.md`.

**Key instance:** the AI-written negation check treated *"If you don't pay, our people will come to your house"* as negated (R3 recall 0.667). False negatives all shared an `if … don't` clause; fixed with clause-scoped negation, tested in `test_r3_threats`.
