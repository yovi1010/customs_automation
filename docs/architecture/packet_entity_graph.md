# Packet entity graph

Schema version: `packet_entity_graph.v1`.

The entity graph is the typed authority for new cross-document relationships.
It separates stable entities from filenames and preserves multiple candidate,
approved, or rejected relationships between invoices, shipments, documents,
references, and declaration lines.

Approved links must cite immutable observation IDs or an auditable reviewer
command. Unknown entities and duplicate IDs fail validation. Downstream domain
adapters consume `DocumentBundle.approved_entity_links()` and
`approved_charge_allocations()`; candidate or ambiguous relationships remain
review-only.

Conflict detection retains all materially different values, source entities,
observation citations, and an explicit reviewer action. Exact charge allocation
uses `Decimal`, prevents duplicate targets, and preserves the original total by
assigning deterministic rounding remainder to the first stable target.

Legacy filename links remain available as compatibility projections while
callers migrate. They are not sufficient evidence for new classification,
origin, or valuation decisions.
