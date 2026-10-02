# Beta journey diagnostics

Enable `CUSTOMS_JOURNEY_ENABLED=true` and `CUSTOMS_OBSERVABILITY_ENABLED=true`
on the testing instance. Set both `CUSTOMS_BATCH_RETENTION_TTL_MINUTES=5760`
and `CUSTOMS_BATCH_RETENTION_MAX_AGE_MINUTES=5760`.

Packets, original uploads, saved job snapshots, reviewer corrections, and linked
OCR artifacts use the existing coordinated deletion service. The absolute cap
is 96 hours from the first upload in a connected packet, regardless of polling
or reopening it. Documents added to an existing packet share its deadline.
Cleanup runs at startup and at most five minutes after the deadline. Existing
explicit holds remain effective; an operator-requested deletion can occur earlier.
This does not recover documents already deleted before activation.

Content-free events are stored in `data/journey.sqlite` for 30 days by default
(`CUSTOMS_JOURNEY_DB_PATH`, `CUSTOMS_JOURNEY_RETENTION_DAYS`). Original documents
remain in the existing protected `batch_files` repository, not event logs.
The event store records pseudonymous session/job/document IDs and links to the
existing retained records. Do not enable raw forensic logging to use this feature.

## What is recorded

- Browser clicks, changed controls, form submits, page navigation, section opens,
  page visibility, and client/network error occurrences. Static translated UI
  labels become stable control IDs. Unknown controls use route and element index.
- Server request start/end, registered route template, duration and HTTP status.
  Routine polling is omitted unless it fails. Health/static requests are excluded.
- Handled flow errors with stable reasons, exception class and code frames;
  HTTP 200 is delivery, not business success. Request, click and domain events
  share an action correlation when available.
- Document acceptance, draft corrections, preview stages/results/discards,
  OCR/finalization/processing workers, existing extraction/readiness events, and
  provider attempt start/success/failure, retry count and total deadline.
- Coordinated retention deletion, retained even after packet content expires.

No field values, DOM text, original filenames, document text, exception messages,
stack locals, prompts, passwords or cookies are included in ordinary events.
The local operator can inspect retained filenames using the inventory command.
Document and reviewer content stays in existing repositories for the packet TTL.

Browser events are best effort (blocked scripts, closed tabs or lost connectivity
can lose them); server events are the evidence that an action reached the app.
Hidden/last activity is not labelled abandonment. Successful HTTP delivery is
not labelled completed calculation/export. The new endpoint accepts bounded,
same-origin session-scoped events and exposes no read access to other sessions.

## Operator commands (run from the application directory)

```bash
.venv/bin/python -m customs_assistant.observability.journey --sessions
.venv/bin/python -m customs_assistant.observability.journey --session ctx_SESSION
.venv/bin/python -m customs_assistant.observability.journey --job JOB_ID
.venv/bin/python -m customs_assistant.observability.journey --session ctx_SESSION --documents
```

Raw session/job IDs and the `ctx_...` identifiers in logs both work. Output is
JSON and can be redirected into a protected incident report. `--documents`
prints private filename/type/size/time metadata for documents still retained;
it never exports copies of the source documents. These commands are local
operator tools; no unauthenticated diagnostics dashboard is added.

`journey.storage_unavailable` means diagnostic persistence failed; application
actions continue. Check disk space and database permissions. SQLite writes have
a bounded one-second busy timeout. Event cleanup occurs on the next recorded
event, at most once per minute; an idle instance may physically retain old events
until the next event. Standard service/application logs retain their own policy.

## Validation

Use mocked providers and synthetic documents:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/test_beta_journey.py tests/test_observability_foundation.py tests/test_llm_provider_observability.py tests/test_provisional_decision_calculation.py tests/test_live_batch_011_retention_service.py -q
node --test tests/test_beta_journey_browser.cjs
```

Coverage includes click-to-HTTP-200 rejection correlation, cross-session isolation,
redaction, database failure, provider deadlines, ingress origin/size validation,
health-probe exclusion, event expiry and document expiry despite recent activity.
