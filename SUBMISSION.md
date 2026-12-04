# Problem 4 – AI Voice Agent Safety & Invariant Verification

**Candidate Name:** Irene Saniya
**Institution & Roll Identifier:** VIT Vellore | 23BAI0222
**GitHub Repository Link:** https://github.com/Irenesaniyas07/yubi-challenge-neri
**Target Commit Hash:** `<SHA>`

## 1. Problem Definition
Audit 100k daily voice-agent calls for policy breaches. I scoped it to **loan collections**, where RBI's recovery-conduct amendment (RBI/2026-27/223, effective 1 Jan 2027) applies. The goal is a verifier whose own guarantees are testable, not another classifier.

## 2. Solution Approach
1. The platform exports transcripts plus call-flow events (verification, handoff).
2. NeRi checks 17 invariants per call: `PASS / VIOLATION / REVIEW / UNVERIFIABLE / NOT_APPLICABLE`.
3. Each finding cites transcript offsets and a SHA-256 of the quote.
4. CRITICAL goes to compliance, REVIEW to a human queue; every verdict is hash-chained.

**Trade-offs:** deterministic rules over an LLM judge, so verdicts are reproducible and defensible; the cost is paraphrase recall, reported in §6. Regulatory, security and policy rules are labelled apart, and the loader rejects citations on non-regulatory rules.

## 3. User Interface
None by design: CLI/JSON output for a compliance pipeline.

## 4. System Architecture & Technical Approach
Each rule is a predicate over (transcript, events, account record, borrower history). Call status precedence: VIOLATION > REVIEW > UNVERIFIABLE > PASS; `NOT_APPLICABLE` never counts as a pass.

- **Ingest:** only identity fields are mandatory, so missing data fails one rule closed instead of rejecting the call.
- **Rules:** event ordering, amount extraction (digits, lakh/crore, words), Luhn/Verhoeff identifier checks, clause-scoped negation.
- **Cross-call state:** per-borrower history; input sorted by `(call_start, call_id)` for order independence.
- **Stack:** standard-library Python; only runtime dependency is `tzdata`; hash-pinned lockfile.

## 5. Invariants, Concurrency & Edge Conditions
Engine guarantees, each tested:
- **E1** one verdict per unique call, malformed included · **E2** replays never double-counted
- **E3** byte-identical output, even with shuffled input · **E4** missing fields, low ASR or empty transcript → `UNVERIFIABLE`
- **E5** evidence hashes re-verify · **E6** heuristic-only evidence reaches REVIEW, never VIOLATION
- **E7** rules applied by call date in IST · **E8** hash chain detects edits, deletions, reordering
- **E9** no raw PAN/Aadhaar/card/account numbers in outputs · **E10** adding a violation never lowers severity

**Adversarial cases:** 07:59:59/19:00:00 and time-zone boundaries; the 1 Jan 2027 switch; a relative answering; verification after disclosure; conditional and borrower-quoted threats; amounts in words or lakh; prompt injection; handoff then resumed demand; replay; stop-then-recall; Hypothesis-generated junk JSON. **100 tests pass.**

## 6. Empirical Benchmarks
**Environment:** Python 3.13, x86-64, single process and thread, seed 11, synthetic calls dated Jan 2027 (`make bench`).

| Metric | Result |
|---|---|
| Throughput (100k calls, end to end) | **1,153 calls/s** ≈ 99.7M/day, **~1,000×** the 100k/day target |
| Per-call latency p50 / p95 / p99 | 0.65 / 1.12 / 1.35 ms |
| Seen phrasings, 16 rules (68,582 positives) | precision **1.00**, recall **1.00** |
| Held-out paraphrases | recall: R3 0.00, R4 0.26, S3 0.00, S4 0.00, P3 0.10 |
| Low-ASR calls passed | 0 / 3,172 |

Seen-phrasing scores only prove internal consistency (the generator shares the lexicons). Held-out recall is the honest number: lexicons don't generalise to paraphrase. That is why E6 exists: a semantic model (next step) can add REVIEW flags but never convict alone.

## 7. Trade-Off Analysis & Scalability Limits
- **Explainability vs recall:** deterministic matching trades paraphrase recall for reproducibility.
- **Batch ordering:** order independence needs a batch window; streaming would need watermarks for late calls.
- **Single hash chain:** writes are sequential, and tail truncation is invisible without anchoring the head hash externally.

**At 10× (1M calls/day ≈ 12/s)** compute is fine; the bottlenecks are the in-memory cross-call store, the single audit writer, and any semantic model. **Remediation:** partition by `borrower_id` (keyed Kafka topics) with per-partition state in RocksDB/Redis; one audit chain per partition with a Merkle root anchored every minute; run the model only on PASS-but-risky calls.

## 8. AI Assistance Audit Log
**Tool:** Claude (Opus 5.5). The full log is in `docs/AI_AUDIT_LOG.md`.

**Key instance:** the AI-written negation check treated *"If you don't pay, our people will come to your house"* as negated, missing threats (R3 seen recall 0.667). Dumping benchmark false negatives showed a shared `if … don't` clause. Fix: clause-scoped negation, conditional negation treated as pressure, plus a regression test.
