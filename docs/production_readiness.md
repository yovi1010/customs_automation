# Production dependency readiness

The application exposes a content-safe runtime readiness report at
`GET /health/readiness` and as a persistent banner on the BATCH page. The
report is operational guidance for a human reviewer. It does not approve a
declaration, establish legal correctness, or permit autonomous filing.

## Deployment and session safety

`CUSTOMS_ENV` accepts `dev`, `demo`, `beta`, and `prod`; `development`,
`local`, and `production` are normalized aliases. Unknown values fail closed.
`demo`, `beta`, and `prod` require a nonblank `SESSION_SECRET` that is not the
known development fallback. The secret value is never returned by readiness
or telemetry.

## Readiness modes

- `developer`: development/testing environment; never production-ready.
- `degraded_review`: review remains available, but one or more production
  dependencies are unavailable, unverified, or the deployment is not `prod`.
- `production_ready`: `prod` environment and all six capability checks pass.

The six independently reported capabilities are product master, origin rules
index, OCR, LLM providers, TARIC content, and the active Bulgarian MISV schema
release. Missing or unverified dependencies are explicit; they are never
treated as successful checks.

The startup checks are read-only and offline. OCR and LLM checks validate the
configured provider, credentials, and installed client library without making
provider calls. Runtime reachability and legal-content currency still require
separate operational monitoring and reviewer validation.

An MISV schema can be production-ready only when
`CUSTOMS_ACTIVE_MISV_RELEASE_MANIFEST` points to an explicitly active,
authoritatively verified, effective, specialist-approved release whose
required root XSD passes checksum verification. The bundled local-unverified
schema remains `degraded_review` by design.

## Operations behavior

The endpoint returns only the typed public report: stable component IDs,
enumerated states, safe version labels, counts, and booleans. It excludes file
paths, provider errors, credentials, and diagnostic messages, uses
`Cache-Control: no-store`, and does not create a browser session.

The report refreshes before health records become stale. Capability and mode
changes are published as PII-safe transition telemetry and fixed-message
health probes. If report construction fails, the endpoint returns HTTP 503 and
the BATCH page displays an unavailable/degraded warning.
