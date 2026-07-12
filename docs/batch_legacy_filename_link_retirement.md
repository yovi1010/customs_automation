# BATCH legacy filename-link retirement

## Inventory and boundary

Filenames are display metadata only. Authoritative snapshots, readiness, domain
dossiers, review commands, and BG415A lineage consume stable entity and observation
IDs. Historical `DocumentLink` storage is converted by
`legacy_link_migration.py`; ambiguous, missing, unscoped, or evidence-free links
become stable review/blocking issues.

The static inventory test prevents new legacy reads outside the reviewed legacy
reconciliation/normalization boundary. That boundary exists only to deserialize
historical packets and produce stable graph relationships; new downstream code must
use `PacketEntityGraph` queries.

## Rollout and rollback

- Migration is deterministic and idempotent; original historical fields are retained.
- Telemetry should count migrated, ambiguous, missing-ID, cross-packet, and
  evidence-free links without recording filenames.
- During the compatibility window, rollback means reading the retained historical
  payload with the previous application release. It never deletes or rewrites data.
- Remove `DocumentLink` storage and the allowlisted boundary only after all retained
  packets have stable document IDs, migration issue counts are zero for the agreed
  observation window, rollback has been rehearsed, and packet/snapshot regressions pass.

Owner: BATCH document-intelligence maintainers. New production imports of the legacy
contract are prohibited by `test_batch_legacy_link_inventory.py`.
