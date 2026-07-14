# Packet corpus metric contract

Version: `packet_corpus.v1` (2026-07-14)

The supported Tier-1 population is explicitly bounded by the languages,
document families, scan-quality bands, and packet shapes in
`tests/fixtures/packet_corpus/manifest.json`. No 95% product claim is valid
outside that population or when the lower 95% confidence bound misses the
agreed threshold.

All ratio metrics expose numerator, denominator, value, and a two-sided Wilson
95% confidence interval. A zero denominator is `not_checked`, never success.

| Metric | Numerator | Denominator |
|---|---|---|
| document type accuracy | documents with exact type | expected documents |
| document role accuracy | documents with exact role | expected documents |
| boundary accuracy | documents with exact ordered page range | expected documents |
| material field accuracy | facts with exact normalized value | expected facts |
| line precision | expected row IDs produced | all produced row IDs |
| line recall | expected row IDs produced | all expected row IDs |
| exact money/currency | rows with exact amount string and ISO currency | rows carrying expected money |
| linking recall | expected stable link IDs produced | expected links |
| blocker recall | expected blocking issue IDs produced | expected blocking issues |
| readiness accuracy | packets with exact readiness state | evaluated packets |
| auto-accept precision | correctly auto-accepted ready packets | all auto-accepted packets |
| abstention rate | explicit abstentions | all evaluated decisions |
| silent-loss rate | expected observations omitted while the workflow reports ready | expected observations |

Abstention is neither a correct answer nor an error. It is reported separately.
Missing rows and pages are recall failures. They count as silent loss only when
the workflow reports ready instead of surfacing review or blocking state. A
wrong auto-accept is always an auto-accept precision failure. Declaration-grade
release promotion additionally requires every required packet to run, every
required packet to pass, and zero critical silent declaration deltas. Reports
order packets and metrics by stable ID and serialize with sorted JSON keys.

The release-gate payload records both the total required packet count and the
evaluated required packet count. Those counts are carried into protected
golden/live evaluation reports so a missing packet cannot be hidden by an
aggregate metric denominator.
