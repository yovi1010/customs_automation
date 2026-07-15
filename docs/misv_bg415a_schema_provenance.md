# MISV BG415A Schema Provenance

This note records the source bundle and scope decision for BGXML-00 before any
MISV schema, workbook, or specification files are committed to this private
repository.

## Source Bundle

- Source archive filename:
  `MISV-TraderSpecification-5.07-Mon Jun 15 17_44_18 EEST 2026 -Wed Jul 01 16_56_33 EEST 2026.7z`
- Schema version: `5.07`
- Root message: `BG415A`
- Initial XSD inspection date: `2026-07-02` (`Europe/Sofia`)
- Full archive and workbook inspection date: `2026-07-15` (`Europe/Sofia`)
- Owner provenance statement: official archive from Bulgarian Customs.
- Release-note date: `2026-05-29`; this is not treated as a verified effective date.
- Source date range encoded in archive filename:
  `Mon Jun 15 17:44:18 EEST 2026` through
  `Wed Jul 01 16:56:33 EEST 2026`
- Repository extraction date: not extracted into the repository for BGXML-00.
  Any future extraction must record the extraction date and per-file checksums
  before source files are committed.

## Scope Decision

The MISV 5.07 BG415A bundle is in scope only for local planning and unsigned
draft XML validation. It is not a live filing integration, not XML signing, not
MISV B2B submission, not a customs acceptance workflow, and not legal clearance
advice.

The intended validation boundary is local draft validation of generated BG415A
XML against the MISV 5.07 schema and related generated metadata. Business
acceptance, live submission, message signing, SOAP/WSDL client behavior, and
later customs response handling remain out of scope until separate tickets
explicitly approve and implement them.

## Redistribution And Commit Decision

Current decision: raw workbook, DOCX, WSDL, release-note, and archive bytes are
not approved for commit. Exact member fingerprints and generated coverage
metadata are approved for this private repository.

BGXML-01 update: the project owner has approved committing only the BG415A XSD
dependency subset required to compile `BG415A.xsd` from MISV 5.07 for local
unsigned draft validation. The raw workbook, DOCX specifications, WSDL, release
notes, source archive, generated XML samples, and any customer data remain out
of scope for git; `source_inventory.json` and `workbook_catalog.json` contain
generated fingerprints and coverage metadata only.

Redistribution and private-repository storage rights are treated as uncertain
until explicitly approved by the project owner or other appropriate reviewer.
Until then, store only checksums, generated metadata, and documentation in git.
Keep raw source files out of git.

If raw source files are approved in a later ticket, the commit must include a
README or equivalent source note plus a checksum manifest for each committed
source file.

## Checksum Strategy

- Archive checksum algorithm: `SHA-256`
- Source archive SHA-256:
  `A713123055D398C16E5306CFA85E8F2B14DED3871A5ED43BA60CE288388F5E0E`
- Future extracted-file checksums must be computed from the raw extracted bytes.
- Future generated catalogues or metadata should reference the archive filename,
  archive checksum, schema version, root message, inspection date, and extraction
  date.
- A future schema bundle should include a `checksums.sha256` manifest covering
  every committed source schema or specification file.

## Data Handling

No raw customer data is introduced by BGXML-00. This ticket commits only
documentation and checksum metadata. The source bundle must continue to be used
as local technical reference material for unsigned draft validation planning
unless a later ticket expands the approved scope.
