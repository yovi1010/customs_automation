# Silver Content Ingestion

This stage is reserved for normalized intermediate JSONL outputs derived from
raw treaties, explanatory notes, nomenclature files, and TARIC measures.

`fixtures/taric_measures_sample.json` is an offline official-style TARIC
measure sample used by focused content tests. Runtime bundle builds ingest files
with this shape from `taric_measures/official_measures.json` under the data
directory, falling back to the legacy processed TARIC cache only when no
structured measure file is present.

Supported structured TARIC measure locations are:

- `data/taric_measures/official_measures.json`
- `data/taric_cache/official_measures.json`
- `data/taric_cache/structured_measures.json`

The importer preserves nested official-style measure data for ADD/CVD
additional codes and manufacturers, quota order/balance/unit metadata,
regulation and Official Journal references, validity dates, geographical areas,
duty expressions, and condition document/proof/licence metadata.
