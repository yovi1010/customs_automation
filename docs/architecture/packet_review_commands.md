# Append-only packet review commands

Schema versions: `packet_review_command.v1` and
`packet_review_command_log.v1`.

Reviewer actions are stored separately from immutable OCR/layout observations.
Every command has a command ID, idempotency key, actor, timestamp, expected
revision, reason, stable target, before/after value, and observation citations.
Goods rows remain typed structures with exact numbers; they are never rendered
to HTML and reparsed as OCR evidence.

Appending requires the current revision. A stale command raises an explicit
revision conflict and has no effect. Retrying an identical idempotency key
returns the existing log; reusing the key with changed content is rejected.
Undo/reopen operations append new commands instead of changing history.

Materialization replays the same base artifact and commands into a stable
projection hash. Command payloads belong in protected packet storage. Runtime
logs may contain command IDs, types, revisions, and hashes, but must not contain
before/after values, goods descriptions, parties, or raw observation text.

Existing route-specific mutation helpers are compatibility adapters during
migration. New review behavior must append a command first and consume the
materialized projection; source artifacts are never mutated.
