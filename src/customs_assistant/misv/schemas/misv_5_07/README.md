# MISV 5.07 BG415A Schema Bundle

This directory contains the approved BGXML-01 XSD subset needed to compile
`BG415A.xsd` for local unsigned draft validation.

- Source archive filename:
  `MISV-TraderSpecification-5.07-Mon Jun 15 17_44_18 EEST 2026 -Wed Jul 01 16_56_33 EEST 2026.7z`
- Source archive SHA-256:
  `A713123055D398C16E5306CFA85E8F2B14DED3871A5ED43BA60CE288388F5E0E`
- Schema version: `5.07`
- Root schema: `BG415A.xsd`
- Extraction date: `2026-07-02`
- Purpose: local schema compilation and validation of human-reviewed draft XML.
- Release manifest: `release_manifest.json` (runtime-verifiable retained artifacts,
  exact fingerprints for unretained official source members, owner attestation,
  and an explicitly unverified effective date).
- Source inventory: `source_inventory.json` (49 member paths, sizes, and SHA-256
  digests; no raw source content).
- Workbook coverage: `workbook_catalog.json` (358 BG415A entries, 150 referenced
  rules, partial implemented-catalog counts, and explicit source anomalies).

The bundle intentionally excludes the raw workbook, DOCX specifications, WSDL,
release notes, archive, generated XML samples, and customer data. Generated
fingerprint and coverage metadata are retained. It is not a
live MISV filing integration, XML signing implementation, customs acceptance
workflow, or legal clearance decision.

Committed XSD files are listed in `checksums.sha256`. The files are under
`xsd/` so their original relative `xs:include` and `xs:import` references
resolve without absolute paths.

Compile check:

```bash
python -m customs_assistant.misv.bg415a.xsd_validator --compile-only
```
