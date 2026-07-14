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

Raw uploads and unapproved derived jobs use one inactivity TTL, configured with
`CUSTOMS_BATCH_RETENTION_TTL_MINUTES` (120 minutes by default). Access refreshes
the packet scope. Expiry and owner deletion remove source bytes, durable job/stage
artifacts, runtime OCR caches, finalized invoice caches, and unreferenced persisted
OCR layout artifacts together. Content-free tombstones retain opaque IDs, owner and
tenant scope, timestamps, checksums/sizes, and a closed deletion reason. Legal holds,
approved export audits, and active approved snapshot ledgers retain the whole linked
packet. Repeating deletion is safe. BG415A reusable profiles are stored in
owner-specific files.

## Deployment encryption and deletion assumptions

SQLite databases and temporary OCR-layout JSON are application-plaintext files;
the application does not provide field-level encryption. Production deployments
must place database files, temporary artifact directories, logs, snapshots, and
backups on encryption-at-rest storage with deployment-owned key rotation and access
controls. Backup expiry and key-destruction schedules must not exceed the approved
retention policy. Local deletion cannot erase provider-side or backup copies; those
systems require separately verified deletion and retention controls.

Default logs and product telemetry may contain safe event IDs, non-reversible
hashes, sizes, counts, timings, statuses, and exception classes, but never raw
document text, filenames, parties, addresses, amounts, response substrings, access
tokens, or secrets. New BATCH routes must use
`_authorized_batch_job`; the static route-inventory test rejects UUID-only access.
