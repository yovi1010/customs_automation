# Precedent Retrieval: ECJ and BTI

## Purpose

Classification precedent retrieval is deliberately split into two phases:

- **Pre-classification retrieval** collects legal and persuasive evidence before
  the TARIC classifier chooses a code.
- **Post-classification retrieval** fetches display enrichment for the final
  selected code.

The system is designed to prefer **precision over recall** for anything shown to
the user. Embeddings can help find candidates, but deterministic gates decide
what may affect warnings or appear in the UI.

## ECJ Retrieval

### Retrieval modes

ECJ retrieval supports two runtime modes through `CUSTOMS_ECJ_MODE`:

- `local`: use the local ECJ index for broad candidate retrieval.
- `llm`: use an LLM/web workflow as a discovery helper.

Both modes now converge on the same display contract.

### Candidate retrieval

The local path uses the ECJ index built from official-source customs cases. It
retrieves a broad candidate set using embeddings plus stored metadata such as:

- detected HS/CN/TARIC headings
- customs-classification signals
- product/context snippets around headings

The LLM/web path may still discover cases, but those results are **not**
displayable on similarity alone.

### Deterministic display gate

An ECJ case is shown only if all of the following are true:

- it resolves to an official EUR-Lex/Cellar document with CELEX, title, date,
  URL, and official text/summary
- the case discusses **customs classification**, not only procedural customs,
  free movement, or adjacent legal principles
- the case contains the same **4-digit HS heading** as the classified item, or
  an explicitly competing heading surfaced during classification
- the case has meaningful product overlap with the classified goods
- the deterministic `relevance_score` is at least `0.8`

Semantic similarity is retained internally as `semantic_score`, but it is only a
candidate-retrieval signal. It is not the reason a case is displayed.

### UI contract

- Display label: `ECJ classification precedent`
- If no case passes the gate, the UI shows no ECJ accordion
- Weak or off-heading ECJ cases must remain hidden even if semantic similarity
  is high

## BTI Retrieval

### Source data

BTIs come from the EU EBTI daily publications feed. The local pipeline is:

1. download or collect the official BTI CSV publications
2. load them into local DuckDB via `setup_bti_database.py`
3. optionally build a Chroma sidecar for product-retrieval recall

The DuckDB store remains the required baseline. Vector retrieval is optional.

### Pre-classification BTI retrieval

Before code selection, the system retrieves BTIs by product description,
material, and intended use.

The runtime path is now **hybrid**:

- deterministic keyword/DuckDB retrieval over BTI description, keywords, and
  classification justification
- optional vector retrieval from the BTI Chroma sidecar
- merge and deduplicate by `BTI_REFERENCE`

Vectors improve recall, especially for wording differences such as:

- `battery pack` vs `accumulator module`
- `lithium-ion` vs `rechargeable battery`

### Deterministic BTI gate

Hybrid candidates must still pass deterministic checks before they can affect
warnings:

- BTI must be active/current
- BTI must contain a usable candidate code
- BTI must have meaningful product comparability, not only a shallow generic
  overlap

Embedding similarity is stored internally, but it never directly triggers a
warning and is never shown to the user.

### Final-code BTI retrieval

After the classifier selects a TARIC/CN code, the system runs a separate final
lookup for that code and filters the result set again.

Only BTIs compatible with the selected code are shown:

- exact TARIC/CN matches may display
- broader or conflicting codes must not display as final supporting BTIs
- outdated BTIs must not display

### Warning behavior

Conflicting BTI warnings are based on **pre-classification** evidence, not on
the final-code BTI display set.

This distinction matters:

- pre-classification BTIs may reveal competing classifications and lower
  confidence
- final-code BTIs are display enrichment for the selected code only

### UI contract

- End users do not see `keyword_score`, `semantic_score`, or other numeric
  retrieval scores
- Final BTIs should be presented as the BTIs supporting the selected code
- Any warning-supporting BTI detail should be treated as audit/review context,
  not as final supporting precedent

## Operational Notes

### BTI setup

Load BTI CSVs:

```bash
python setup_bti_database.py --csv-dir data/bti_csvs
```

Load BTI CSVs and build the optional BTI vector sidecar in one pass:

```bash
python setup_bti_database.py --csv-dir data/bti_csvs --build-vector-index
```

### ECJ setup

Build or refresh the ECJ local index:

```bash
python setup_ecj_index.py
python setup_ecj_index.py --update
```

## Production Defaults

- ECJ and BTI exact/deterministic retrieval must remain usable without vectors
- vector retrieval is optional sidecar enrichment
- missing vector sidecars must degrade gracefully
- anything shown to the user must satisfy the deterministic compliance gate for
  that source family
