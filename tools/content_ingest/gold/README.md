# Gold Content Ingestion

This stage builds the read-only runtime bundle:

- `src/customs_assistant/data/regulatory_content/content.db`
- `src/customs_assistant/data/regulatory_content/manifest.json`

Run `python setup_data.py` from the repository root to build the current bundle.

For a repeatable local production build, run the combined build-and-validate
wrapper. It writes local artifacts by default and emits a diagnostics JSON file:

```powershell
python tools/content_ingest/gold/build_production_content.py `
  --data-dir src/customs_assistant/data `
  --output-dir src/customs_assistant/data/regulatory_content `
  --corpus-version production-local-YYYYMMDD `
  --diagnostics content-production-diagnostics.json
```

When a normalized TARIC baseline and daily publications are available, let the
production wrapper rebuild the current-state measures before building the
SQLite bundle:

```powershell
python tools/content_ingest/gold/build_production_content.py `
  --data-dir src/customs_assistant/data `
  --output-dir src/customs_assistant/data/regulatory_content `
  --taric-baseline "C:\path\to\baseline-or-full-export" `
  --taric-delta "C:\path\to\TARIC_20260520_1915.zip" `
  --taric-delta "C:\path\to\TARIC_20260521_1915.zip" `
  --corpus-version production-local-YYYYMMDD `
  --diagnostics content-production-diagnostics.json
```

This writes `src/customs_assistant/data/taric_measures/official_measures.json`,
rebuilds `content.db`, refreshes manifest row counts, and includes replay
diagnostics under `taric_state_replay` in the production diagnostics JSON.

If a Chroma origin vector index has been built separately, record it in the
manifest while keeping exact SQLite + FTS retrieval mandatory:

```powershell
python tools/content_ingest/gold/build_origin_vector_index.py `
  --content-db src/customs_assistant/data/regulatory_content/content.db `
  --manifest src/customs_assistant/data/regulatory_content/manifest.json `
  --output-dir src/customs_assistant/data/regulatory_content/origin-chroma `
  --embedding-provider openai `
  --embedding-model text-embedding-3-small `
  --replace
```

The vector builder reads stable `origin_content_chunks.chunk_id` values and
stores the full chunk text checksum as Chroma metadata. It updates
`manifest.json` and the SQLite `content_manifest` row with the index path,
directory checksum, and vector index version. Choose
`--embedding-provider openai` or `--embedding-provider ollama` for a one-off
build, or set `CUSTOMS_EMBEDDING_PROVIDER=openai` /
`CUSTOMS_EMBEDDING_PROVIDER=ollama` in the environment. For Ollama, pass
`--embedding-model nomic-embed-text` and optionally `--ollama-base-url
http://localhost:11434`. When embeddings are disabled, runtime retrieval still
uses exact rules and SQLite FTS.

If the vector index was built by another process, record its path and checksum
while building the content bundle:

```powershell
python tools/content_ingest/gold/build_production_content.py `
  --origin-vector-index-path C:\path\to\origin-chroma `
  --origin-vector-index-checksum <sha256> `
  --origin-vector-index-version production-local-YYYYMMDD
```

Validate the built bundle with:

```powershell
python tools/content_ingest/gold/validate_content_bundle.py `
  --diagnostics content-bundle-diagnostics.json
```

The validator checks required table counts, manifest source checksums, manifest
chunk/FTS count consistency, optional vector-index health, per-agreement origin
coverage, and TARIC measure risk coverage. CI builds a small tracked fixture
bundle from `tools/content_ingest/ci_fixtures` and uploads the diagnostics JSON
as a build artifact, so the cloud check does not depend on a developer
machine's larger local data cache.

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
