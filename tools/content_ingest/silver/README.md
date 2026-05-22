# Silver Content Ingestion

This stage is reserved for normalized intermediate JSONL outputs derived from
raw treaties, explanatory notes, nomenclature files, and TARIC measures.

`fixtures/taric_measures_sample.json` is an offline official-style TARIC
measure sample used by focused content tests. Runtime bundle builds ingest files
with this shape from `taric_measures/official_measures.json` under the data
directory, falling back to the legacy processed TARIC cache only when no
structured measure file is present.

## TARIC Measure Fixtures

Supported structured TARIC measure locations are:

- `data/taric_measures/official_measures.json`
- `data/taric_measures/official_measures.xml`
- `data/taric_cache/official_measures.json`
- `data/taric_cache/official_measures.xml`
- `data/taric_cache/structured_measures.json`
- `data/taric_cache/structured_measures.xml`

The importer preserves nested official-style measure data for ADD/CVD
additional codes and manufacturers, quota order/balance/unit metadata,
regulation and Official Journal references, validity dates, geographical areas,
duty expressions, and condition document/proof/licence metadata.

Normalize official-style JSON or XML exports with:

```powershell
python tools/content_ingest/silver/normalize_taric_measures.py `
  raw_official_measures.json raw_official_measures.xml `
  --output src/customs_assistant/data/taric_measures/official_measures.json `
  --report taric-measure-quality-report.json
```

TARIC XLSX export ZIPs or directories from the browser/raw-data download can
also be normalized directly. The parser joins the `Measures`,
`Measure_Conditions`, `Measure_Footnotes`, `Add_Codes`, `Certificates`, and
`Footnotes` tables into the same `official_measures.json` contract:

```powershell
python tools/content_ingest/silver/normalize_taric_xlsx_export.py `
  "C:\Users\vikto\Downloads\TARIC_20260519 19_15.zip" `
  --output src/customs_assistant/data/taric_measures/official_measures.json `
  --report taric-xlsx-quality-report.json
```

Daily update ZIPs should be replayed onto a retained baseline export before the
result is treated as a full production corpus. A single daily ZIP only contains
the changed rows for that publication window.

Replay daily ZIPs chronologically and emit the same `official_measures.json`
contract used by the gold bundle builder with:

```powershell
python tools/content_ingest/silver/replay_taric_daily_deltas.py `
  "C:\Users\vikto\Downloads\TARIC\TARIC DATA\2026\May" `
  "C:\Users\vikto\Downloads\TARIC_20260520_1915.zip" `
  --output src/customs_assistant/data/taric_measures/official_measures.json `
  --report taric-replay-report.json
```

Full monthly/baseline Excel packages can also be staged table-for-table before
relationship joins or replay logic are applied. The staging parser classifies
the official baseline workbooks for duties import/export, measure conditions,
measure footnotes, measure exclusions, legal basis, geographical areas,
additional codes, Box 44 certificates, declarable codes, nomenclature,
nomenclature footnotes, footnote descriptions, and CCT exchange rates:

```powershell
python tools/content_ingest/silver/normalize_taric_baseline.py `
  "C:\Users\vikto\Downloads\TARIC\TARIC DATA\2026\May" `
  --output data\taric_baseline_staging.json `
  --report taric-baseline-report.json
```

Use `--metadata-only` for quick completeness checks when you only need row
counts and source diagnostics. Correlation tables, dual-use/REACH mappings,
CBAM guidance, F-gases, deforestation, and other top-level regulatory files are
supplementary content sources rather than core TARIC baseline tables.

The report counts valid/invalid records and highlights production-critical
coverage gaps: ADD/CVD, quotas, licence/proof requirements, manufacturer review,
additional-code capture, condition-document capture, quota metadata,
geographical group/exclusion scope, missing regulation IDs, missing Official
Journal references, missing validity start dates, and missing duty expressions.

## Origin Treaty Fixtures

`fixtures/origin_treaty_sample.json` documents the offline contract for treaty
origin extraction. Runtime bundle builds ingest these files from:

- `origin_treaties/agreements.json`
- `origin_treaties/agreements.jsonl`
- `origin_rules/treaties.json`
- `origin_rules/treaties.jsonl`

Each JSON agreement object may be top-level or nested under `agreements` or
`records`. JSONL files should contain one agreement object per line.

Agreement fields:

- `metadata` or `agreement`: `slug`, `display_name`, optional `parties`,
  `scheme_type`, `effective_from`, `effective_to`, and optional `source`.
- `articles`: `article_number` or `article`, `title`, `text`,
  `citation_anchor` or `anchor`.
- `psr_rules` or `psr`: `hs_range` or `code`, optional `description`,
  `rule_text` or `rule`, optional `is_ex_rule`, dates, `source_citation`,
  and `citation_anchor` or `anchor`.
- `core_rules`: optional `rule_type` or `category`, `title`, `text`, and
  `citation_anchor` or `anchor`.

Core-rule categories are normalized to `proof_requirements`,
`direct_transport`, `insufficient_operations`, `cumulation`, `tolerance`, or
`other`. HS/CN ranges are normalized to digits-only ranges while preserving
`ex` markers, for example `ex CN 6201.20 - 6201.90` becomes
`ex 620120-620190`.

Normalize offline treaty extraction outputs with:

```powershell
python tools/content_ingest/silver/normalize_origin_treaties.py `
  extracted_treaty_records.jsonl `
  --output src/customs_assistant/data/origin_treaties/agreements.json `
  --report origin-treaty-quality-report.json `
  --coverage-report origin-treaty-coverage-report.json
```

Captured bronze manifests can be used as inputs without listing each captured
file. If the bronze manifest records a `parser_profile` per source, those
profiles are applied automatically:

```powershell
python tools/content_ingest/silver/normalize_origin_treaties.py `
  --bronze-manifest src/customs_assistant/data/origin_treaties/bronze/origin_treaty_manifest.json `
  --output src/customs_assistant/data/origin_treaties/agreements.json `
  --report origin-treaty-quality-report.json `
  --minimum-coverage-status partial
```

The normalizer accepts:

- the existing `agreements.json` shape,
- JSON/JSONL extraction records with `record_type`/`kind` values of
  `agreement`, `article`, `psr`, or `core_rule`,
- profile-parsed official HTML/text captures via `--parser-profile`, including
  `pem`, `ceta`, `uk-eu`, `eu-japan`, `eu-korea`, `eu-switzerland`,
  `eu-turkey`, `eu-singapore`, `eu-vietnam`, `gsp-standard`, `gsp-plus`, and
  `gsp-eba`,
- simple extracted text files with `agreement_slug:`, `display_name:`,
  `parties:`, and `## Article`, `## PSR`, or `## Core` section headings,
- plain `Article ... - Title`, `PSR ... - Description`, and
  `Core ... - Title` headings,
- pipe-delimited PSR rows:
  `| PSR | hs_range | description | rule_text | citation | anchor |`.

Profile parsing injects the canonical agreement metadata and aliases while
preserving article/PSR citation anchors from source IDs, falling back to stable
generated anchors when a row has no source ID.

Reports use the shared `AgreementCoverageReport` and `ContentQualityReport`
contracts when available. Partial coverage is reported as a warning; invalid
records are reported as blocked issues and cause a non-zero exit unless
`--allow-invalid` is supplied. `--minimum-coverage-status` adds blocked
quality-gate issues for agreements below the requested coverage level and
returns a non-zero exit for CI runs.

Coverage is calculated from the normalized records:

- `metadata-only`: no articles, PSRs, or required core-rule categories.
- `partial`: at least one content category exists, but one or more required
  categories are missing.
- `full`: articles, PSRs, proof requirements, direct transport,
  insufficient operations, and cumulation are all present.
