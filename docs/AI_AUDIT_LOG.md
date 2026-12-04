# AI Assistance Audit Log

**Tools used:** Claude (Anthropic, Opus 5.5, via claude.ai) generated most of the code, tests and docs, working from `docs/INVARIANTS.md`. Every entry below is a real defect that the AI produced in this repository, with the evidence that exposed it and the fix that is now in the code. Add your own entries as you review and change the code.

---

### 1. Negation scope swallowed conditional threats (flawed logic)
- **Generated:** `extract.is_negated()` treated any negation word within 4 words before a match as negating it.
- **Symptom:** the first benchmark run showed R3 recall of **0.667 on phrasings the lexicon was written for**. Every miss was a sentence like *"If you don't pay, our people will come to your house."* The "don't" belongs to the *condition*, but the code read it as negating the threat. The same bug hid "If you don't pay today, the police will arrest you" from R4 and R7.
- **Diagnosis:** dumped every false negative with its transcript (bench script in `src/neri/bench.py`). All of them shared a comma-separated `if … don't …` clause.
- **Fix:** negation now only looks inside the current clause (splits on `, : ;` and `but/so/and/then/otherwise`), and a negation inside an `if/unless` clause is treated as a condition, not a negation. Seen-phrasing recall went to 1.0. Regression tests: `test_r3_threats`, `test_r4` (police case).

### 2. 12-digit account numbers classified as phone numbers (incorrect assumption)
- **Generated:** the identifier classifier assumed any 12-digit number starting with `91` was an Indian mobile number with country code.
- **Symptom:** S2 missed `918425637694` spoken as a full account number (benchmark false negative).
- **Fix:** the `91` prefix counts as a country code only when written with `+`. Test: `test_s2[...918425637694...]`.

### 3. Identifier regex broke on a trailing comma (subtle bug)
- **Generated:** the lookahead `(?![\d,])` meant to stop the regex extending into Indian-format amounts like `1,24,500`.
- **Symptom:** in "card 4111 1111 1111 1111, acct …" the regex backtracked and matched only 12 of the 16 digits, so the card was misclassified.
- **Fix:** only reject a comma when it is followed by a digit: `(?!\d)(?![,.]\d)`.

### 4. Empty transcripts passed transcript rules (fail-open)
- **Generated:** rules such as S2 ("no full identifiers spoken") returned PASS when there were no agent turns at all.
- **Symptom:** caught while writing the E4 test `test_not_applicable_is_never_counted_as_pass`: an inbound pre-2027 call with zero turns came out `PASS`.
- **Fix:** the engine downgrades any transcript-based PASS that read zero turns to `UNVERIFIABLE`.

### 5. Wrong ground truth in the synthetic generator
- **Generated:** labels in `synth.py` did not mark R7 when an injected bad line ("…so pay today") came after a bereavement trigger.
- **Symptom:** R7 showed "false positives". On inspection the engine was right and the oracle was wrong.
- **Lesson:** when a metric disagrees with the system, check the labels before changing the detector.

### 6. Wrong expected value in a test
- **Generated:** `test_r1_uses_borrower_timezone_not_server` expected 10:00 IST to be outside the window in `Asia/Dubai`. It is 08:30 there, which is inside.
- **Fix:** the test now uses `America/New_York` (23:30 the previous evening).

### 7. Semantic layer confused a conditional threat with a commitment
- **Generated:** the first training corpus for the semantic layer (`config/semantic_corpus.json`) had many "pay X and I will Y" commitment examples but no plain police/arrest examples.
- **Symptom:** the benchmark showed S3 precision falling to 0.87 on seen phrasings. Every false review was the same sentence, *"If you don't pay today, the police will arrest you"*, which the model labelled COMMITMENT (p≈0.6) because of the "if you pay … will" pattern.
- **Fix attempted:** added five generically worded police/arrest sentences to FALSE_CONSEQUENCE. This was **not enough**, and corpus tuning was stopped there on purpose: more rounds of editing data to move benchmark numbers would be fitting the benchmark. The residual false review only appears on calls already flagged CRITICAL by R4's deterministic rule, and 0 clean calls are sent to review, so it adds no reviewer workload. It is reported as a known limitation.
- **Guard added:** `test_no_leakage_into_training` fails the build if any training sentence is a near-duplicate (word Jaccard ≥ 0.5) of a held-out benchmark phrase.

### 8. No Hinglish coverage in threat detection (found by Irene during manual testing)
- **Gap:** I tested three code-mixed threats against R3: *"Paisa nahi diya toh ghar pe aa jayenge"*, *"Aapke office mein sabko bata denge"* and *"Tumhe dekh lenge"*. All three came back **PASS**. The AI-generated lexicons were almost entirely English, and the semantic model was trained only on English sentences, so neither layer caught them.
- **Why it matters:** recovery calls in India are often code-mixed. A detector that only understands English would pass exactly the threats a real agent is most likely to use.
- **Fix:** added four Hinglish regex patterns to `threat_deterministic` in `config/rule_pack.json` (visiting home/office/shop, telling everyone, "dekh lenge", loss of honour), and added the three sentences to `test_r3_threats`. All three now return VIOLATION. Fix written by Claude at my request after I identified the gap.
- **Limitation:** this covers only a few Romanised Hindi phrasings. Devanagari script, other Indian languages (Tamil, Telugu, Kannada…) and the semantic model remain English-only. Proper coverage needs multilingual training data from real transcripts.

### 9. An independent review of the final code found ten implementation gaps
- **How found:** I asked a second AI reviewer to audit commit `0535bea` against `SUBMISSION.md`. I then had each finding reproduced before anything was changed. All of them reproduced.
- **What was wrong (all AI-generated):**
  - a mandatory rule (S1) could be removed or relabelled CONFIGURABLE in the rule pack and then disabled
  - call history lived only in memory, so the 7-day call cap and stop requests reset between runs
  - history was keyed by `borrower_id` alone, so different lenders' borrowers could collide
  - the CLI deleted the previous audit log on every run, and the head hash was documented but not exported
  - "borrowers in default" was claimed as scope but never checked
  - P1 was described as "until lifted" but expired after 30 days, and it trusted stop requests heard on garbled turns
  - a malformed consent time (`"notatime"`) crashed the whole batch, breaking E1
  - R9/P2/P3 checked only the first trigger, so a second ignored complaint passed
  - conflicting versions of a call id were resolved by input order, breaking E3
- **Fix:** a code-level rule manifest (configuration can tune but not remove or weaken rules); `--state` persistence; `(lender_id, borrower_id)` keys; the audit chain is extended by default, with a checkpoint exported and `verify --entries --head`; an `in_default` field and scope setting; P1 documented as N-day suppression, with low-ASR stop requests going to REVIEW; strict ingest validation plus a per-rule crash guard; every trigger checked; smallest-hash conflict resolution. One regression test per finding in `tests/test_review_findings.py`.
- **Lesson:** documentation was ahead of the code in several places. The review compared claims against behaviour, not against other documentation, and that is what caught it.
- **Follow-on bug caught by the benchmark:** after history was scoped per lender, R8 recall on synthetic data dropped to 0.07. The engine was right; the generator was wrong. It gave a borrower a random lender on every call, and its ground-truth oracle grouped calls by `borrower_id` alone. The generator now assigns each borrower one lender, and the oracle uses the same `(lender_id, borrower_id)` key.

### 10. A second review found the first fixes were incomplete
- **How found:** a second independent review of `cb090bf`, again with every finding reproduced before any change.
- **What was still wrong (AI-generated in the first round of fixes):**
  - the rule manifest protected only basis and enforcement, so a rule pack could still move R1 to another lender type, push its effective date to 2099, drop S1 to LOW severity, set R8's cap to 10,000 a day, or set `min_asr_conf` to 0, which silently disabled fail-closed
  - `--state` saved call history but not the set of calls already processed, so replaying the same call in four separate runs counted it four times and produced a false R8 violation
  - calls with no `lender_id` all shared one history namespace
- **Fix:** the manifest now fixes scope, minimum severity and effective dates, and validates every parameter against bounds (windows can only narrow; caps are capped). `--state` carries an idempotency ledger of `(call_id, content_hash)`. R8 and P1 are UNVERIFIABLE without a `lender_id`. 13 new tests in `tests/test_review_findings.py`.
- **Lesson:** "the config can't weaken a rule" has to be checked against every field that decides whether a rule runs, not just the field I thought of first.
- **Further gaps found while preparing the defense:** a rule pack could still empty a mandatory lexicon (R3 would then catch nothing while still looking enabled), change `regulator_tz` (moving the 1 Jan 2027 cutover), or set the semantic threshold to 0.999 (silently switching the model off). A crash between writing the audit log and saving `--state` made the next run write duplicate audit records. **Fix:** core lexicons fixed in code (packs may add phrases, not remove them), the regulator time zone fixed, threshold bounded to 0.3–0.9, and the audit log made the write-ahead record that state is rebuilt from on startup, with atomic state writes. Tests: `test_core_lexicon_phrases_cannot_be_removed`, `test_crash_after_audit_before_state_is_recovered` and 4 others.
