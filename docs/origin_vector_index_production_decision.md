# Origin Vector Index Production Decision

## Decision

Production ships with deterministic origin retrieval as the default:

- Exact product-specific rules from the content bundle remain mandatory.
- SQLite FTS over treaty text remains mandatory.
- Vector retrieval is optional sidecar enrichment only.
- A missing vector sidecar must never block origin analysis.

This means the production default is **FTS-only**, with an optional Chroma
sidecar enabled only when the regulatory content manifest declares one and the
runtime has an embedding provider configured.

## Supported Modes

| Mode | Production role | Cost | Privacy | Notes |
| --- | --- | --- | --- | --- |
| FTS-only | Default and required baseline | No embedding cost | Local retrieval only | Used for every corpus, including sidecar fallback. |
| OpenAI vectors | Optional sidecar | One-time build embeddings plus per-query embeddings | Sends treaty chunks during build and retrieval prompts at query time | Best hosted-quality option when API cost and data handling are acceptable. |
| Ollama vectors | Optional sidecar | No API spend, but local compute and model operations | Local when Ollama host is controlled | Good privacy posture, but quality and latency depend on the local model. |
| Required vectors | Not approved | Higher operational and rebuild risk | Provider-dependent | Rejected for production because origin must remain available without vectors. |

## Runtime Contract

The content manifest is the only runtime signal for a vector sidecar:

- `origin_vector_index_path`
- `origin_vector_index_checksum`
- `origin_vector_index_version`

When `origin_vector_index_path` is absent, runtime uses exact rules plus FTS and
surfaces a diagnostic that vector retrieval is disabled for the corpus.

When the path is present but the sidecar is missing, invalid, or embeddings are
disabled/unavailable, runtime falls back to exact rules plus FTS and records a
recoverable diagnostic. This is not a fatal error.

## Rebuild Contract

An optional vector sidecar must be rebuilt when any of these change:

- Origin treaty chunks or product-specific rule source content.
- Chunking or stable chunk ID policy.
- Embedding provider.
- Embedding model.
- Vector index schema, collection name, metadata shape, or checksum algorithm.

The sidecar checksum and version must be updated in the manifest after rebuild.
SPR-011 owns the builder/tooling implementation; this document only defines the
production decision and runtime contract.

## Operational Default

Default configuration keeps `CUSTOMS_EMBEDDING_PROVIDER=disabled`. Operators may
choose `openai` or `ollama` for optional sidecar use, but production readiness
must be assessed against the FTS-only path first.
