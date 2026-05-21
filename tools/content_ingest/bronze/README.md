# Bronze Content Ingestion

This stage stores raw regulatory source material exactly as received and records
source checksums. The MVP builder currently reads the checked-in or locally
copied legacy sources through `setup_data.py`.

Place unmodified official TARIC measure exports under the local data directory
before normalization, for example:

- `data/taric_measures/official_measures.json`
- `data/taric_cache/official_measures.json`

The importer accepts an array directly or an object with `records`, `measures`,
`items`, or `data`. Keep the raw official field names and nested regulation,
quota, additional-code, and condition/document objects intact.

## TARIC Measure Page Capture

For parser development and audit evidence, raw DDS2 TARIC consultation pages can
be captured with:

```powershell
python tools/content_ingest/bronze/fetch_taric_measure_pages.py `
  --taric-code 7318156890 `
  --simulation-date 2026-05-19 `
  --language en `
  --output-dir src/customs_assistant/data/taric_measures/bronze
```

This stores raw HTML and metadata with checksums. It is a bronze capture tool;
structured official JSON/XML exports should still be normalized through the
silver TARIC measure normalizer before gold bundle builds.

## TARIC Daily Publication ZIP Capture

Official DDS2 TARIC daily update ZIPs can be detected and captured from the
daily-publications page. The helper parses the publication table, compares it
with an existing bronze manifest, downloads only new ZIPs by default, and writes
immutable checksum-suffixed files plus `taric_daily_publications_manifest.json`:

```powershell
python tools/content_ingest/bronze/fetch_taric_daily_publications.py `
  --output-dir src/customs_assistant/data/taric_daily_publications/bronze `
  --limit 10
```

Use `--dry-run` to inspect the currently listed files without downloading them,
`--since-date YYYY-MM-DD` to constrain the publication window, and `--force` to
redownload files that already appear in the manifest.

## Origin Treaty Source Capture

Raw treaty protocols, annexes, or OCR/transcription outputs can be downloaded or
copied into bronze storage with checksums and a repeatable manifest. The
checked-in official source list covers the current EU-first treaty set:

```powershell
python tools/content_ingest/bronze/capture_origin_treaties.py `
  --source-manifest tools/content_ingest/bronze/origin_treaty_official_sources.json `
  --output-dir src/customs_assistant/data/origin_treaties/bronze
```

The source manifest stores Publications Office Cellar URLs, agreement slugs,
display names, and parser profiles for each source. Silver treaty normalization
can then consume the bronze manifest directly and apply the correct parser
profile per source:

```powershell
python tools/content_ingest/silver/normalize_origin_treaties.py `
  --bronze-manifest src/customs_assistant/data/origin_treaties/bronze/origin_treaty_manifest.json `
  --output src/customs_assistant/data/origin_treaties/agreements.json `
  --report origin-treaty-quality-report.json `
  --coverage-report origin-treaty-coverage-report.json `
  --minimum-coverage-status partial
```

Local files can also be captured explicitly:

```powershell
python tools/content_ingest/bronze/capture_origin_treaties.py `
  raw/eu-example-origin-protocol.txt `
  --output-dir src/customs_assistant/data/origin_treaties/bronze `
  --agreement-slug eu_example `
  --display-name "EU Example Agreement"
```

The helper writes immutable captured files named with their SHA-256 prefix and
`origin_treaty_manifest.json` containing source path, captured path, byte count,
checksum, capture timestamp, optional agreement metadata, source title, content
type, and parser profile.
