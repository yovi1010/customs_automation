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
