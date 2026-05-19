# Gold Content Ingestion

This stage builds the read-only runtime bundle:

- `src/customs_assistant/data/regulatory_content/content.db`
- `src/customs_assistant/data/regulatory_content/manifest.json`

Run `python setup_data.py` from the repository root to build the current bundle.

Validate the built bundle with:

```powershell
python tools/content_ingest/gold/validate_content_bundle.py `
  --diagnostics content-bundle-diagnostics.json
```

The validator checks required table counts and manifest source checksums. CI
builds a small tracked fixture bundle from `tools/content_ingest/ci_fixtures`
and uploads the diagnostics JSON as a build artifact, so the cloud check does
not depend on a developer machine's larger local data cache.

To reproduce the CI content build locally:

```powershell
python tools/content_ingest/gold/build_content_bundle.py `
  --legacy-data-dir tools/content_ingest/ci_fixtures/data `
  --output-dir ci-content-bundle `
  --corpus-version ci-fixture

python tools/content_ingest/gold/validate_content_bundle.py `
  --db ci-content-bundle/content.db `
  --manifest ci-content-bundle/manifest.json `
  --data-dir tools/content_ingest/ci_fixtures/data `
  --diagnostics content-bundle-diagnostics.json
```

For official TARIC measures, copy the structured export into
`data/taric_measures/official_measures.json` before building. Gold ingestion
stores declaration-facing measure fields in `taric_measures` and keeps the
source-specific quota/restriction details as JSON metadata in `content.db`.
