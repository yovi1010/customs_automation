# Declaration-grade packet corpus v2026-07-14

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

`declaration_grade_set5_set8.json` adds fully synthetic SET_5 PVC and SET_8
phosphoric-acid fact patterns. Each has ready, needs-review, and blocked
variants with content-addressed labels for document segments, fields, invoice
rows, declaration-line links, tariff groups, classification, origin, valuation
additions/exclusions, effective measures, supplementary units, and readiness.
The root manifest pins this fixture set by SHA-256. Release evaluation fails
closed unless every required packet runs and there are zero critical silent
declaration deltas.
