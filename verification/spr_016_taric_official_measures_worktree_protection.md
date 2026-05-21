# SPR-016 TARIC Official Measures Worktree Protection

Protected on: 2026-05-21

Worktree: `C:\Users\vikto\Desktop\Taric\taric-official-measures-v2`

Branch: `codex/taric-official-measures-v2`

Base commit: `88bb54035e5a01c7da66d49598972fb487137e2e`

Stored stash:

```text
stash@{0} 5f29133f53ea36c5befb719a098245100da06867 On codex/taric-official-measures-v2: SPR-016 protect taric-official-measures-v2 local edits
```

Dirty files preserved in the worktree:

- `src/customs_assistant/core/content/taric_measures.py`
- `tests/test_taric_measure_normalization.py`
- `tools/content_ingest/silver/normalize_taric_measures.py`

Diff summary at protection time:

```text
src/customs_assistant/core/content/taric_measures.py        | 73 +++++++++++++++++++++-
tests/test_taric_measure_normalization.py                  | 45 +++++++++++--
tools/content_ingest/silver/normalize_taric_measures.py    |  4 ++
3 files changed, 116 insertions(+), 6 deletions(-)
```

Restore command:

```powershell
git -C C:\Users\vikto\Desktop\Taric\taric-official-measures-v2 stash apply 5f29133f53ea36c5befb719a098245100da06867
```

Notes:

- `git stash create` plus `git stash store` was used so the worktree remained dirty and available for inspection.
- No cleanup, branch deletion, reset, checkout, or file revert was performed.
