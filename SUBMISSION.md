# Problem 4 – AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Irene Saniya
**Institution & Roll Identifier:** VIT Vellore | 23BAI0222
**GitHub Repository Link:** https://github.com/Irenesaniyas07/yubi-challenge-neri
**Target Commit Hash:** `<SHA>`

## 1. Problem Definition
Audit 100k daily voice-agent calls for policy breaches. v0.1 is scoped to **recovery calls by commercial banks** (excluding Small Finance, Payments, Regional Rural and Local Area Banks) to **borrowers in default**, under RBI/2026-27/223 (effective 1 Jan 2027). Other lender types need their own rule packs. Treating an AI agent as a "recovery agent" is my interpretation.

## 2. Solution Approach
1. The platform exports transcripts plus call-flow events (verification, handoff).
2. NeRi evaluates **17 call-level rules**: R1–R9 (RBI-based), S1–S4 (security baseline), P1–P4 (lender policy). Each gets `PASS / VIOLATION / REVIEW / UNVERIFIABLE / NOT_APPLICABLE`.
3. Each finding cites transcript offsets and a SHA-256 of the span.
4. NeRi emits status, severity and routing metadata; queues and alerts are downstream integrations, outside v0.1.

**Trade-offs:** deterministic rules decide VIOLATION; a semantic model catches paraphrases but only raises REVIEW. R5, R6, R9 and R7's callback workflow are marked *derived* controls, not verbatim RBI mandates; the loader rejects citations on non-regulatory rules.

## 3. User Interface
None by design: CLI/JSON output for a compliance pipeline.

## 4. System Architecture & Technical Approach
Each rule is a predicate over (transcript, events, account record, borrower history). Call status: VIOLATION > REVIEW > UNVERIFIABLE > PASS; if nothing applies, `NO_APPLICABLE_RULES`, never PASS.

- **Ingest:** only identity fields are mandatory; missing data fails one rule closed.
- **Rules:** event ordering, amount extraction (digits, lakh/crore, words), Luhn/Verhoeff checks (format validity, not ownership), clause-scoped negation.
- **Semantic stage:** hashed n-grams + softmax regression trained at load on a hand-written corpus; crc32 features and seeded SGD keep it deterministic; threshold 0.5 fixed before benchmarking.
- **Cross-call state:** per-borrower history; input sorted by `(call_start, call_id)`.
- **Stack:** standard-library Python + `tzdata`; hash- and digest-pinned.

## 5. Invariants, Concurrency & Edge Conditions
Engineering invariants, tested across the system (map in `docs/INVARIANTS.md` §8):
- **E1** one verdict per unique call · **E2** replays skipped; same ID with new content reported as conflict
- **E3** byte-identical output under shuffled input · **E4** missing fields, low ASR or empty transcript → `UNVERIFIABLE`
- **E5** evidence hashes re-verify · **E6** heuristic/ML-only evidence reaches REVIEW, never VIOLATION
- **E7** rules applied by call date in IST · **E8** hash chain detects edits, interior deletions, reordering; tail truncation needs an externally anchored head hash
- **E9** no raw PAN/Aadhaar/card/account numbers in outputs (quotes redacted, spans hashed) · **E10** adding a violation never lowers severity

**PASS means no applicable check fired, not proof of safety.** **Adversarial cases:** time-window and time-zone boundaries; the 1 Jan 2027 switch; relative answering; verification after disclosure; conditional and borrower-quoted threats; prompt injection; replay; Hypothesis-generated junk; train/test leakage guard. **110 tests pass.**

## 6. Empirical Benchmarks
`make bench` (104,938 synthetic calls, seed 11, 3 repeats; generation untimed). Xeon 2.3 GHz, 2 cores, 7.8 GB, Linux, Python 3.13, single thread. Full TP/FP/FN tables: `docs/BENCHMARKS.md`.

| Metric | Result |
|---|---|
| Throughput, median of 3 (range 87.0–90.0 s) | **1,201 calls/s**; 1,106 with audit writes |
| Latency p50 / p95 / p99 (model cache off) | 2.8 / 4.1 / 5.8 ms |
| Peak memory | 1.5 GB (whole batch in memory) |
| Held-out recall, lexicons only | R3 0.00 · R4 0.26 · S3 0.00 · S4 0.00 · P3 0.10 |
| Held-out recall, + semantic REVIEW | R3 **1.00** · R4 **1.00** · S3 **0.67** · S4 **1.00** · P3 0.10 |
| Clean calls sent to REVIEW | **0 / 50,673** |
| Low-ASR calls passed | 0 / 3,172 |

Seen phrasings score 1.00 on 15 rules (S3 precision 0.86); that only proves internal consistency. One author wrote corpus and paraphrases, so held-out numbers are optimistic. P4 has no synthetic positives (unit-tested instead).

## 7. Trade-Off Analysis & Scalability Limits
- **Explainability vs recall:** rules convict; the model only flags.
- **Batch ordering:** order independence needs a batch window; streaming needs watermarks. Holding the batch in memory costs 1.5 GB per 100k calls.
- **Hash chain:** sequential writes; append-only storage is a deployment property.

**At 10× (1M calls/day ≈ 12/s)** compute is fine; bottlenecks are memory, the in-memory cross-call store and the single audit writer. **Remediation:** stream in windows partitioned by `borrower_id` (keyed Kafka topics) with state in RocksDB/Redis; per-partition audit chains with a Merkle root anchored every minute.

## 8. AI Assistance Audit Log
**Tool:** Claude (Opus 5.5). Full log with eight entries (entry 8 found by me): `docs/AI_AUDIT_LOG.md`.

**Key instance:** the AI-written negation check treated *"If you don't pay, our people will come to your house"* as negated, missing threats (R3 seen recall 0.667). Dumping benchmark false negatives showed a shared `if … don't` clause. Fix: clause-scoped negation, conditional negation treated as pressure, regression test `test_r3_threats`.
