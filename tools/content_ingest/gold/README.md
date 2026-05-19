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
runs the same validation and uploads the diagnostics JSON as a build artifact.

For official TARIC measures, copy the structured export into
`data/taric_measures/official_measures.json` before building. Gold ingestion
stores declaration-facing measure fields in `taric_measures` and keeps the
source-specific quota/restriction details as JSON metadata in `content.db`.
