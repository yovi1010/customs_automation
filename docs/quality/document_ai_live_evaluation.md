# Protected document-AI evaluation

Version: `document_ai_eval.v2`

Live evaluation is an opt-in integration workflow. The default test suite does
not instantiate a provider and `execute_live_evaluation()` returns
`not_checked` without calling the injected provider runner. An authorized run
must provide both `enabled=True`, a run authorization token, and complete
provider/model/prompt/parser/config/code/corpus metadata. Missing gates fail
closed before any provider call.

Only an approved redacted corpus can produce release-eligible live evidence. A
separately authorized private pilot is permitted for diagnosis but is tagged as
non-promotable. The provider adapter remains outside the deterministic contract
so unit tests cannot accidentally call a provider SDK. A live report must be
reviewed as a restricted CI artifact; it must contain opaque failure IDs, never
raw document text, customer identifiers, credentials, or provider payloads.

## Promotion gate

`evaluate_promotion()` compares a candidate with the current baseline. It
requires minimum samples and checks line recall/precision, exact money and
currency, auto-accept precision, classifier calibration, provider success,
cost, latency, and every family/template cohort. A global average cannot hide a
safety or cohort regression. Every report records the prior configuration as a
rollback pointer.

The default release floors match EPIC #464: line recall 95%, line precision
98%, exact money/currency 99%, and auto-accept precision 99.8%. A point estimate
does not pass when its lower two-sided Wilson 95% confidence bound misses the
floor. Zero denominators are `not_checked`; missing or partial required-packet
coverage and evaluator self-replays are `insufficient_evidence`. Observed
silent errors, declaration deltas, failed required packets, or quality below a
floor are rejected. Silent loss requires zero observed errors and is not
averaged with other metrics.

`evaluate_evaluation_suite()` closes the release gate only when both an
independent golden report and an approved-redacted live report pass for the
same provider, model, prompt, parser, configuration, and code candidate. An
explicitly authorized private-customer pilot may be useful diagnostically, but
it is not approved-redacted release evidence and remains
`insufficient_evidence`.

`execute_live_corpus_evaluation()` is the async integration boundary for a
runtime prediction adapter. It does not import a provider SDK and will not call
the adapter unless live evaluation is enabled and authorized. The report bridge
preserves corpus numerators, denominators, intervals, required-packet coverage,
declaration deltas, and the silent-error count. Markdown output contains
counts, confidence intervals, policy limits, and opaque blockers only.
Unknown live cost or latency is rendered as `not checked` and blocks release;
it is never encoded as a misleading zero.

Even with no observed errors, the minimum independent denominators needed for
the Wilson lower bound to clear the EPIC floors are 73 expected lines for 95%
recall, 189 produced lines for 98% precision, 381 money-bearing rows for 99%
exact money/currency, and 1,917 auto-accepted decisions for 99.8% auto-accept
precision. Any observed error increases the required denominator.

Provider failure and detected drift produce `needs_review`; cohort drift is
quarantined. Shadow observations are sorted and stripped of raw text, and never
replace the production decision.

## Correction intake

`CorrectionRegressionIntake` deduplicates candidates by SHA-256 of source bytes
and stores only the digest, family, and expected labels. Raw payloads are
discarded. Candidates remain `quarantined` until a named human reviewer approves
promotion into the corpus.

Run the offline contract gate with:

```powershell
$env:CUSTOMS_USE_MOCK_LLM='true'
python -m pytest tests/test_document_ai_live_eval_contract.py tests/test_document_ai_promotion_policy.py tests/test_document_ai_evaluation_suite.py tests/test_document_ai_shadow_report.py tests/test_correction_regression_intake.py -q
```

A real live report requires separate authorization and credentials. It is not a
condition for running or passing the offline suite and must not be committed.
