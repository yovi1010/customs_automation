# Protected document-AI evaluation

Version: `document_ai_eval.v1`

Live evaluation is an opt-in integration workflow. The default test suite does
not instantiate a provider and `execute_live_evaluation()` returns
`not_checked` without calling the injected provider runner. An authorized run
must provide both `enabled=True`, a run authorization token, and complete
provider/model/prompt/parser/config/code/corpus metadata. Missing gates fail
closed before any provider call.

Only the approved redacted corpus may be supplied to the injected provider
adapter. The adapter remains outside the deterministic contract so unit tests
cannot accidentally call a provider SDK. A live report must be reviewed as a
restricted CI artifact; it must contain opaque failure IDs, never raw document
text, customer identifiers, credentials, or provider payloads.

## Promotion gate

`evaluate_promotion()` compares a candidate with the current baseline. It
requires minimum samples and checks line recall/precision, exact money and
currency, auto-accept precision, classifier calibration, provider success,
cost, latency, and every family/template cohort. A global average cannot hide a
safety or cohort regression. Every report records the prior configuration as a
rollback pointer.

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
python -m pytest tests/test_document_ai_live_eval_contract.py tests/test_document_ai_promotion_policy.py tests/test_document_ai_shadow_report.py tests/test_correction_regression_intake.py -q
```

A real live report requires separate authorization and credentials. It is not a
condition for running or passing the offline suite and must not be committed.
