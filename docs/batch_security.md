# BATCH security and retention

BATCH jobs, derived artifacts, review commands, readiness results, and exports are
commercially sensitive. A job UUID is only an identifier. Every repository lookup
and HTTP route must also match the signed-session owner and tenant scope. Missing,
wrong-owner, and wrong-tenant resources return the same not-found behavior.

Raw uploads are limited per file and session, MIME-sniffed, and session-scoped.
PDFs have a page cap; zipped Office documents have an expanded-size cap. Malformed
documents fail closed. Operators can tune these controls with
`CUSTOMS_MAX_FILE_SIZE_MB`, `CUSTOMS_MAX_SESSION_SIZE_MB`,
`CUSTOMS_MAX_PDF_PAGES`, `CUSTOMS_MAX_ARCHIVE_EXPANDED_MB`,
`CUSTOMS_MAX_ARCHIVE_MEMBERS`, and `CUSTOMS_MAX_ARCHIVE_COMPRESSION_RATIO`.

Unapproved jobs expire after two hours without access. Owner deletion removes raw
and derived job payloads and leaves a minimal tombstone (job ID, owner/tenant scope,
time, and reason). Legal holds, approved export audits, and active approved snapshot
ledgers prevent deletion. Repeating deletion is safe. BG415A reusable profiles are
stored in owner-specific files.

INFO and higher logs and product telemetry may contain identifiers, state names,
counts, and timings, but never raw document text, filenames, parties, addresses,
amounts, access tokens, or secrets. New BATCH routes must use
`_authorized_batch_job`; the static route-inventory test rejects UUID-only access.
