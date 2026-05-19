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

## Origin Treaty Source Capture

Raw treaty protocols, annexes, or OCR/transcription outputs can be copied into
bronze storage with checksums and a repeatable manifest:

```powershell
python tools/content_ingest/bronze/capture_origin_treaties.py `
  raw/eu-example-origin-protocol.txt `
  --output-dir src/customs_assistant/data/origin_treaties/bronze `
  --agreement-slug eu_example `
  --display-name "EU Example Agreement"
```

The helper writes immutable captured files named with their SHA-256 prefix and
`origin_treaty_manifest.json` containing source path, captured path, byte count,
checksum, capture timestamp, and optional agreement metadata. Silver treaty
normalization can consume the manifest directly with `--bronze-manifest`.
