# Packet corpus contract baseline — 2026-07-14

Corpus version: `2026-07-14`
Evaluation mode: deterministic oracle replay (`CorpusPrediction.from_expected`)
Packets: 24 total; 6 declaration-grade SET_5/SET_8 variants

This baseline verifies the label contract, metric denominators, report
serialization, and release-gate behavior. It is not a claim about live OCR,
LLM, TARIC, or national acceptance accuracy. Provider and workflow outputs
must be converted to `CorpusPrediction` and evaluated separately before any
accuracy claim or promotion.

| Metric | Contract replay |
|---|---:|
| Field precision / recall | 36/36 / 36/36 |
| Exact money and currency | 8/8 |
| Group consistency | 6/6 |
| Blocking issue recall | 11/11 |
| Silent-loss rate | 0/74 |
| Declaration-delta count | 0 |
| Critical silent error count | 0 |

The deterministic release gate passes only because this is an exact oracle
replay. Tests also prove that a wrong ready-state classification, a missing
required packet, any failed required packet, or any critical silent error
blocks promotion.
