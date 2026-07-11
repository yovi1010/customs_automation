# Packet corpus baseline — 2026-07-11

Base revision: `1d80a3d35ba2ab565a846bc439680d8c4bc010a3` (`origin/master` at ticket start).

The pre-change offline packet snapshot gate was run unchanged with mock
providers. Result: **9 passed** in `tests/regression/test_packet_regression.py`.
No expected snapshot was modified or weakened.

The new v1 corpus contains 18 fully synthetic contract packets. Its initial
self-consistency report has 18/18 packets matching their labels. This is a
schema/evaluator baseline, not evidence that the production pipeline achieves
100% accuracy: the new corpus predictions are not yet wired to runtime output.
Later tickets must record actual pipeline predictions and may claim 95% only
for a declared population whose held-out lower confidence bound clears the
target, with silent loss and wrong auto-accept measured separately.
