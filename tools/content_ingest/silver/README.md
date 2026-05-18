# Silver Content Ingestion

This stage is reserved for normalized intermediate JSONL outputs derived from
raw treaties, explanatory notes, nomenclature files, and TARIC measures.

`fixtures/taric_measures_sample.json` is an offline official-style TARIC
measure sample used by focused content tests. Runtime bundle builds ingest files
with this shape from `taric_measures/official_measures.json` under the data
directory, falling back to the legacy processed TARIC cache only when no
structured measure file is present.
