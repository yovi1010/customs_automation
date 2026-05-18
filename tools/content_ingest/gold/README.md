# Gold Content Ingestion

This stage builds the read-only runtime bundle:

- `src/customs_assistant/data/regulatory_content/content.db`
- `src/customs_assistant/data/regulatory_content/manifest.json`

Run `python setup_data.py` from the repository root to build the current bundle.

For official TARIC measures, copy the structured export into
`data/taric_measures/official_measures.json` before building. Gold ingestion
stores declaration-facing measure fields in `taric_measures` and keeps the
source-specific quota/restriction details as JSON metadata in `content.db`.
