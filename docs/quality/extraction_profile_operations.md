# Extraction profile activation and rollback

Extraction profiles are versioned as one unit: evidence-pack, prompt, parser,
fusion, coverage, and repair policy versions move together. Candidate results
remain shadow-only until the protected EXTRACT-011 evaluation passes globally
and for every supported family, new failure clusters are reviewed, and an
attributable activation event is recorded.

## Activation

1. Retain the currently active profile as the rollback pointer and confirm it
   will remain readable for at least 90 days.
2. Review the redacted protected-evaluation report and its product-owner,
   customs-compliance, and engineering approvals.
3. Confirm sample, safety, per-family, latency, and cost gates pass. A cost
   exception requires explicit product-owner approval in the activation
   evidence; latency and safety failures cannot be waived.
4. Append the activation event, set `CUSTOMS_EXTRACTION_PROFILE` to the event's
   profile name, and restart workers. The event disables shadow for the newly
   active profile.
5. Run a synthetic smoke extraction and verify its safe extraction trace reports
   the exact activated profile version.

## Immediate rollback

1. Read the active activation event and select its recorded prior profile. Do
   not edit or regenerate reviewed packet snapshots.
2. Apply the rollback configuration atomically:
   `CUSTOMS_EXTRACTION_PROFILE=<prior profile>` and
   `CUSTOMS_EXTRACTION_SHADOW_ENABLED=false`.
3. Restart all extraction workers so no new run retains the superseded profile.
4. Run a synthetic smoke extraction through the normal packet route.
5. Verify the new run's PII-safe trace reports the prior profile version and
   that existing reviewed snapshots still report their originally recorded
   profile version.
6. Retain both activation and rollback events. They are append-only audit
   records and must not be overwritten or removed.

Provider degradation, profile errors, or cost/latency limit breaches route the
candidate comparison to `needs_review`. They do not cancel or replace a valid
active result and never become silent success.
