# Declaration-grade packet corpus v2026-07-11

This corpus is fully synthetic and licensed CC0-1.0. It defines the Tier-1
population and measurement contract for BATCH document intelligence; it does
not contain customer documents or autonomous customs conclusions.

`manifest.json` contains development and held-out packet labels. Evaluation
tools must receive its path explicitly. Application runtime code must never
load held-out expected labels. The compact v1 corpus establishes schema,
coverage, denominators, and a reproducible pre-change baseline; later tickets
may add saved OCR/layout artifacts without changing stable IDs.

Tier-1 families are commercial invoices, packing lists, transport documents,
origin evidence, technical sheets, and prior declarations. Every family has a
ready, needs-review, and blocked packet. Packet shapes cover clean PDFs,
scans, rotations, mixed/bundled pages, duplicate pages, credit notes,
multi-invoice/multi-currency/locales, split tables, and missing support.

Do not tune prompts or extraction logic against held-out expected payloads.
Corpus changes require review because they change product acceptance evidence.
