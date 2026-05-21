# SPR-050 Customer Discovery Validation Plan

## Purpose

Validate whether Customs Assistant should prioritize Product Master, Batch Review,
or Origin Qualification as the next commercial wedge. The plan is designed for
customer discovery with customs brokers, import compliance managers,
e-commerce operators, freight forwarders, and customs consultants.

The validation must produce evidence about:

- Workflows buyers already repeat often enough to justify software.
- Pain points that are expensive, risky, or frequent today.
- Trust requirements before users rely on AI-supported customs work.
- Pricing signals tied to measurable time, risk, or throughput gains.
- Integrations that determine whether adoption is practical.

## Target Participants

Recruit 20 to 25 interviews across the five buyer/user groups. Prioritize people
who personally review classifications, origin claims, valuation adjustments,
or declaration documentation at least weekly.

| Persona | Target count | Must learn |
| --- | ---: | --- |
| Customs brokers | 5 | How entry prep, review, and client evidence collection actually happen. |
| Import compliance managers | 5 | How internal controls, audit trails, and broker oversight shape purchase decisions. |
| E-commerce operators | 4 | Where high-volume SKU onboarding and classification maintenance break down. |
| Freight forwarders | 4 | Whether customs support is a margin driver, support burden, or retention feature. |
| Customs consultants | 4 | Which expert workflows are repeatable enough to productize without losing trust. |

## Core Workflow Hypotheses

### Product Master

Teams with recurring SKUs need a maintained product classification and compliance
memory more than a one-off chatbot. This wedge wins if participants describe
repeated SKU enrichment, historical ruling reuse, broker handoffs, and audit
defense as painful recurring work.

### Batch Review

Teams processing invoices, packing lists, and declaration drafts need an assisted
review queue that catches missing data, questionable TARIC codes, origin flags,
and valuation adjustments before filing. This wedge wins if participants already
operate a queue, spreadsheet, inbox, or checklist with high throughput pressure.

### Origin Qualification

Teams selling across agreements need transparent preferential origin assessment
that ties BOM data, manufacturing steps, treaty rules, and evidence gaps into a
defensible recommendation. This wedge wins if origin work is frequent, commercially
valuable, and blocked by interpretation complexity rather than missing data alone.

## Discovery Cadence

1. Run five pilot interviews, one per persona, to test the script and scoring.
2. Review notes within 24 hours and remove leading questions.
3. Run the remaining interviews in two batches of 8 to 10.
4. Hold a 45-minute synthesis review after each batch.
5. Stop early only if one wedge clearly passes the decision thresholds.

## Interview Structure

Each call should take 45 minutes. Do not demo first. Start with current behavior,
then test workflows with lightweight scenarios.

| Minute | Topic | Output |
| ---: | --- | --- |
| 0-5 | Role, volume, markets, and product mix | Participant context |
| 5-15 | Recent customs workflow walkthrough | Current-state map |
| 15-25 | Pain points, cost, delay, and risk | Ranked pain inventory |
| 25-32 | Trust requirements and review expectations | Adoption constraints |
| 32-38 | Pricing and value signal probes | Willingness-to-pay evidence |
| 38-43 | Integrations and implementation blockers | Adoption path |
| 43-45 | Referral and follow-up permission | Next participant leads |

## Required Questions

### Workflow Validation

- Walk me through the last time you classified, reviewed, or corrected a customs
  item before filing.
- What systems, documents, spreadsheets, and people were involved?
- Where did work wait for another person, document, or external lookup?
- Which steps are repeated enough that you have templates, checklists, or saved
  examples?
- If an assistant handled the first draft, what would you still insist on
  reviewing manually?

### Pain Points

- What causes the most rework in this workflow?
- What causes the most delay?
- What creates the most audit or penalty anxiety?
- How often does this happen in a normal month?
- What do you do today when the answer is uncertain?

### Trust Requirements

- What evidence would you need before accepting an AI-assisted recommendation?
- Which sources must be cited for classification, origin, valuation, or duty work?
- How should the product show confidence, ambiguity, and missing evidence?
- What must be logged for internal review or audit defense?
- Which mistakes would make the product unacceptable even if it saved time?

### Pricing Signals

- What is the approximate cost of one review, correction, delay, or consultant
  escalation today?
- Which metric would make budget approval easiest: time saved, fewer broker
  escalations, faster SKU onboarding, fewer corrections, or better audit records?
- Would pricing make more sense per user, per shipment, per SKU, per document, or
  per managed product master?
- What budget already pays for adjacent tools, broker services, or consultants?
- At what price would this feel too cheap to trust, reasonable to trial, and too
  expensive to justify?

### Integration Requirements

- Which systems must Customs Assistant read from or write to for adoption?
- Where do product master data, invoices, packing lists, BOMs, and rulings live?
- Is CSV/XLSX import enough for a pilot, or is an ERP, TMS, WMS, broker portal, or
  e-commerce platform integration required?
- Who owns integration approval and security review?
- What export format would fit your current filing or broker handoff process?

## Scenario Prompts

Use these prompts after the current-state walkthrough. Ask participants to react
to the workflow, not to the technology.

### Product Master Scenario

You upload recurring product data and historical decisions. The system drafts
classification, origin, and evidence records, flags stale or risky items, and
exports broker-ready product master rows.

Validate:

- Does this match an existing recurring job?
- Which fields must be present before it is useful?
- Who owns maintenance and approval?
- What would trigger a re-review?

### Batch Review Scenario

You upload invoices and packing lists. The system creates a review queue with
classified lines, missing data checks, duty-impact warnings, origin flags, and
human approval states before broker handoff or filing.

Validate:

- Does this reduce real review time or only move work around?
- Which warnings would be trusted enough to act on?
- How should reviewers resolve uncertainty?
- What throughput would justify switching?

### Origin Qualification Scenario

You upload a BOM and manufacturing description. The system identifies possible
agreements, evaluates the rule of origin, highlights gaps, and creates an audit
packet for a human decision.

Validate:

- Is origin qualification frequent enough to be a wedge?
- Is BOM quality good enough for software to help?
- Which treaty or market coverage matters first?
- What proof is needed before a claim is made?

## Scoring Rubric

Score each interview from 0 to 3 for every dimension. Record direct evidence for
each score, not just the number.

| Dimension | 0 | 1 | 2 | 3 |
| --- | --- | --- | --- | --- |
| Frequency | Rare or annual | Quarterly | Monthly | Weekly or daily |
| Pain intensity | Mild annoyance | Noticeable delay | Expensive rework | Revenue, filing, or penalty risk |
| Current workaround | No process | Ad hoc messages | Spreadsheet/checklist | Dedicated queue, tool, or expert |
| Trust path | Rejects AI assistance | Needs broad manual redo | Accepts cited draft | Accepts cited draft plus review workflow |
| Budget signal | No buyer | Unclear owner | Adjacent budget | Active budget or urgent project |
| Integration feasibility | Blocked | Heavy custom work | CSV/XLSX pilot works | Existing API/export path |

## Evidence Capture Template

Create one note per interview with these fields:

- Participant persona
- Company size band
- Import/export markets
- Shipment, SKU, or document volume band
- Workflow currently used
- Top three pain points
- Trust requirements
- Pricing signal
- Must-have integrations
- Product Master score
- Batch Review score
- Origin Qualification score
- Strongest quote or paraphrased evidence
- Follow-up action

Do not store commercial names, invoice values, or personally identifying details
in shared notes unless the participant explicitly approved that use.

## Decision Thresholds

Move a wedge into build planning only if it meets all of these thresholds:

- At least 8 participants score it 2 or higher for frequency.
- At least 8 participants score it 2 or higher for pain intensity.
- At least 6 participants describe an existing workaround they would replace.
- At least 5 participants identify a concrete buyer, budget, or purchasing path.
- At least 5 participants say CSV/XLSX import/export is enough for a first pilot,
  or name one repeated integration that can anchor the pilot scope.
- No unresolved trust requirement would make the workflow unusable in regulated
  customs work.

If no wedge passes, do not build a feature. Run a second discovery pass focused
on the strongest persona and the highest-scoring workflow step.

## Synthesis Output

The final synthesis should include:

- Recommended wedge: Product Master, Batch Review, Origin Qualification, or no
  build yet.
- Persona most likely to pilot first.
- Jobs-to-be-done statement.
- Top five validated pain points.
- Trust and audit requirements.
- Pricing model recommendation.
- Required integrations for pilot and for production.
- Product risks that must be retired before engineering starts.
- Three pilot design partners and the reason each is qualified.

## Quality Bar

The plan is complete when a teammate can run the interviews without additional
context, score the results consistently, and make a build/no-build recommendation
from the evidence rather than from enthusiasm. Tiny compass, sharp enough to
avoid wandering into the feature fog.
