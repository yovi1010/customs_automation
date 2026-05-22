# SPR-062 Competitive Positioning Pilot Package

## Purpose

Package the declaration workflow into a pilot offer that can be shown to
qualified customers without implying autonomous filing or replacing licensed
customs judgment. The pilot should prove that Customs Assistant can reduce
review time, catch declaration errors earlier, and create a reusable audit trail
for classification, origin, valuation, completeness, approval, and broker
handoff work.

This package extends the SPR-050 customer discovery validation plan. Discovery
still decides whether the market is worth pursuing; this package defines what a
high-quality pilot conversation, demo, and evidence set should contain once a
qualified buyer is ready to evaluate the declaration workflow.

## Positioning Thesis

Customs Assistant is a reviewer-first declaration workbench for teams that need
evidence-backed customs decisions before a broker handoff or filing system
submission. It is not positioned as a generic chatbot, a direct filing engine,
or a replacement for customs brokers.

The competitive wedge is:

- Evidence-cited line review across classification, TARIC measures, origin, and
  valuation in one workflow.
- Review-by-exception queues that make missing documents, uncertain decisions,
  and approval blockers visible before filing.
- Declaration-ready exports and audit dossiers that reduce back-and-forth
  between importers, brokers, consultants, and internal compliance teams.
- Human approval, decision lineage, and liability guardrails designed for
  regulated customs work.

## Ideal Customer Profiles

### ICP 1: Import Compliance Manager At A Mid-Market Importer

Best first-fit buyer for the pilot.

- Imports recurring products into the EU or UK at least weekly.
- Reviews invoices, packing lists, product specifications, origin proofs, and
  broker entry drafts before or after filing.
- Owns audit readiness, classification records, origin claims, and broker
  oversight, but does not want to build a filing system.
- Has enough volume that manual spreadsheet review causes delay, rework, or
  missed evidence, but can still run a CSV/XLSX or document-upload pilot.
- Success is measured by faster review cycles, fewer broker escalations, fewer
  missing evidence issues, and stronger audit records.

### ICP 2: Customs Broker Operations Lead

Strong pilot candidate when the broker wants differentiated review quality
rather than only data entry automation.

- Handles repeated importer document packs with variable evidence quality.
- Maintains review queues, exception comments, and client follow-up requests.
- Needs a way to triage missing data, risky TARIC decisions, origin claim gaps,
  and valuation adjustments before entry preparation is finalized.
- Success is measured by higher first-pass completeness, fewer client emails per
  entry, faster exception resolution, and clearer reviewer signoff.

### ICP 3: High-SKU E-Commerce Or Marketplace Operator

Secondary pilot fit when SKU onboarding and recurring product maintenance are
the bottleneck.

- Adds or updates many products that need classification, origin, and landed
  cost assumptions before sale or import.
- Uses spreadsheets or catalog exports that can feed a pilot without deep ERP
  integration.
- Needs batch evidence capture and stale-decision review before broker handoff.
- Success is measured by faster SKU readiness, fewer classification corrections,
  and better reuse of approved product decisions.

## Pilot Qualification Checklist

Advance a prospect into a pilot only when these conditions are true:

- They can provide sanitized or synthetic document packs that represent real
  recurring work.
- A named customs, compliance, broker operations, or finance owner can evaluate
  outcomes.
- The team has a repeated declaration review workflow, not only rare one-off
  advisory questions.
- CSV/XLSX import and declaration-ready export are acceptable for the first
  pilot, or one repeated export format can be scoped clearly.
- A human reviewer will remain responsible for final approval before broker
  handoff or filing.
- They agree that shared notes must not contain commercial names, invoice
  values, or personally identifying details unless explicitly approved.

Do not start a pilot when the customer requires direct filing, live production
credentials, unsupported national filing APIs, or unreviewed automated customs
decisions as the first deliverable.

## Sample Document Sets

Use sanitized sample packs that mirror likely pilot workflows. Each pack should
have a clear expected outcome and at least one seeded exception so the demo can
show review-by-exception behavior.

| Set | Documents | Proves | Seeded exception |
| --- | --- | --- | --- |
| Core import review | Commercial invoice, packing list, transport document, product specification | Intake, line normalization, classification workbench, TARIC enrichment, completeness checks | Missing material or technical specification for one line |
| Preferential origin claim | Invoice origin statement, supplier declaration, BOM, manufacturing notes, through transport evidence | Origin preference review, proof validation, PSR evidence, direct-transport review, audit trail | Missing supplier declaration or unsupported cumulation claim |
| Valuation adjustment | Invoice, purchase order, freight invoice, insurance note, royalty or assist memo | UCC Article 70-74 valuation worksheet and dutiable adjustment visibility | Freight or royalty treatment needs reviewer confirmation |
| Regulatory measure check | Product spec, certificate or licence reference, measure-sensitive product line | TARIC measure enrichment, additional evidence requests, approval blockers | Licence, certificate, quota, or additional-code evidence is incomplete |
| Broker handoff loop | Reviewed declaration lines, broker comments, correction request, final approved export | Human approval queue, comments, correction loops, filed-reference capture | Broker asks for classification or origin evidence before filing |

All samples should be synthetic or anonymized. Avoid real company names, real
invoice values, and participant-identifying details in reusable demo material.

## Benchmark Scenarios

The pilot should include five repeatable benchmark scenarios. They can be mapped
to the existing golden benchmark style, but they must be customer-readable and
safe to show in discovery or sales conversations.

1. Classification ambiguity: A product description is plausible for two headings
   until technical attributes are provided. The system should surface evidence
   gaps and require reviewer confirmation.
2. Origin preference gap: A line has a claimed preferential origin benefit, but
   proof, BOM, PSR, or direct-transport evidence is incomplete. The system
   should prevent a silent preferential claim and explain the missing evidence.
3. Valuation adjustment: Invoice value alone is not enough because freight,
   insurance, royalties, assists, or related-party context may affect customs
   value. The worksheet should show the adjustment basis and unresolved
   assumptions.
4. Regulatory measure blocker: TARIC enrichment identifies a certificate,
   licence, quota, additional code, or anti-dumping concern that must be
   resolved before approval.
5. Broker handoff correction: A reviewer-approved package receives a broker
   comment. The workflow should preserve comments, evidence links, correction
   status, and final export readiness.

Each benchmark should record input documents, expected reviewer action, expected
export output, expected audit evidence, and whether the scenario is a pass,
partial pass, or fail.

## Success Metrics

The pilot is successful only if it produces measurable operational evidence.

| Outcome | Pilot metric | Target signal |
| --- | --- | --- |
| Time saved | Median minutes from document upload to reviewer-ready package | At least 35 percent faster than the current review path |
| Error reduction | Seeded issues found before approval | At least 90 percent of seeded classification, origin, valuation, and evidence issues detected |
| Audit readiness | Decisions with cited source evidence and reviewer signoff | 100 percent of approved demo lines include evidence and a human decision |
| Handoff quality | Broker or downstream reviewer follow-up items per package | At least 30 percent fewer repeated clarification loops |
| Adoption fit | Users willing to run a second pilot batch using their own sanitized documents | At least 2 qualified accounts request follow-up evaluation |
| Pricing signal | Buyer can name an existing budget, avoided cost, or willingness-to-pay range | At least 2 qualified accounts provide a concrete budget path |

Track results per persona so the team can decide whether the first commercial
wedge is importer compliance, broker operations, or high-SKU catalog review.

## Pricing Hypotheses

Use pricing probes to learn value, not to force a final package too early.

- Importer compliance pilot: Fixed pilot fee for a limited number of document
  packs, then subscription by reviewed declaration lines or active product
  records.
- Broker operations pilot: Team subscription plus usage tier based on monthly
  reviewed entries, with value tied to reduced client back-and-forth and faster
  exception handling.
- High-SKU operator pilot: Batch onboarding package plus ongoing product master
  maintenance fee, with value tied to SKU readiness and reuse of approved
  evidence.
- Premium add-on hypothesis: Audit dossier export, regulatory change review, or
  broker handoff templates may justify a higher tier when buyers identify audit
  defense or correction avoidance as the budget driver.

During pilots, capture whether the buyer values time saved, avoided broker
emails, fewer corrections, faster SKU launch, reduced consultant escalation, or
audit readiness most. Do not treat interest without a budget owner as pricing
validation.

## Liability And Compliance Language

Use plain guardrail language in the pilot deck, statement of work, and demo
script:

- Customs Assistant provides decision support, evidence organization, and
  workflow controls for human reviewers.
- The product does not make autonomous customs declarations, replace licensed
  customs brokers, or guarantee a classification, origin, valuation, duty, tax,
  or admissibility outcome.
- A qualified reviewer must approve every declaration line before broker handoff,
  filing, or customer reliance.
- Source citations, evidence gaps, assumptions, confidence signals, reviewer
  comments, and approvals must remain visible in the audit record.
- Customers remain responsible for the legal accuracy of declarations and for
  deciding whether broker, counsel, or authority guidance is required.
- Pilot data should be sanitized or synthetic unless a written agreement covers
  production data handling, retention, and confidentiality.

Legal counsel should review final contractual terms before any paid pilot uses
production data.

## Broker And Importer Handoff Expectations

Define responsibilities before a pilot starts:

- Importer provides product facts, invoices, packing lists, origin proofs, BOMs,
  valuation context, and reviewer approvals.
- Broker provides filing requirements, entry format expectations, review
  comments, and filed-reference numbers when available.
- Customs Assistant produces normalized lines, evidence-linked decisions,
  unresolved blockers, approval status, broker-ready exports, and an audit
  evidence package.
- The pilot does not require direct filing into national customs systems.
- Correction loops must preserve the original evidence, the reviewer decision,
  the broker comment, the changed field, and final approval.

The preferred first handoff format is CSV/XLSX plus an audit dossier. A custom
ERP, TMS, WMS, broker portal, or filing integration should become a follow-up
scope only after the pilot proves value.

## Demo Path

Run the demo as a realistic review workflow, not as a model showcase.

| Minute | Demo step | Proof point |
| ---: | --- | --- |
| 0-5 | Confirm current declaration review path and pain | Anchors the demo in the prospect's workflow |
| 5-10 | Upload sanitized document pack | Shows document intake and immutable evidence lineage |
| 10-18 | Review extracted shipment facts and declaration lines | Shows normalization, source warnings, and editable review state |
| 18-25 | Resolve classification and TARIC measure issues | Shows ambiguity handling, regulatory blockers, and evidence requests |
| 25-32 | Review origin preference and valuation worksheet | Shows missing proof, direct transport, BOM, and dutiable adjustment logic |
| 32-38 | Complete approval queue and blocker resolution | Shows human signoff and review-by-exception workflow |
| 38-43 | Export broker package and audit dossier | Shows handoff readiness and audit evidence |
| 43-45 | Capture success metric fit and next data set | Converts demo interest into pilot evidence |

End every demo by asking which step saved real time, which step reduced risk,
which output would still be rejected by the broker or internal reviewer, and
what data set they would use for a paid pilot.

## Pilot Operating Model

Recommended pilot length is four weeks.

- Week 1: Confirm scope, sanitize document packs, define benchmark scenarios,
  and agree success metrics.
- Week 2: Run first sample set, collect reviewer feedback, and adjust handoff
  format.
- Week 3: Run second sample set or customer-sanitized set, measure cycle time,
  issue detection, and audit output quality.
- Week 4: Hold decision review covering success metrics, pricing signal,
  integration needs, liability objections, and next commercial step.

The pilot output should be a concise decision memo with:

- Qualified ICP and buyer owner.
- Benchmark results and failed assumptions.
- Time saved, issue detection, audit readiness, and handoff quality evidence.
- Pricing and budget signal.
- Required production integrations.
- Legal, compliance, or data-handling blockers.
- Recommendation to convert, extend discovery, or stop.

## Quality Bar

This package is complete when a teammate can qualify a pilot prospect, choose a
sanitized evidence set, run a declaration-workflow demo, explain liability and
handoff limits, capture pricing signals, and decide whether the customer should
move toward a paid pilot without inventing new materials during the call.
