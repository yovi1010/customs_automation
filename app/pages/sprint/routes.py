"""FastHTML sprint tracker page."""

import hmac
import os
from enum import StrEnum

from fasthtml.common import *
from pydantic import BaseModel, Field


class SprintStatus(StrEnum):
    """Sprint workflow states shown on the board."""

    BLOCKED = "Blocked"
    BACKLOG = "Backlog"
    READY = "Ready"
    IN_PROGRESS = "In Progress"
    REVIEW = "Review"
    DONE = "Done"


class SprintTask(BaseModel):
    """A single sprint ticket displayed on the tracker board."""

    ticket_id: str = Field(description="Stable sprint ticket identifier.")
    title: str = Field(description="Short ticket title.")
    status: SprintStatus = Field(description="Current sprint status.")
    owner: str = Field(default="Codex", description="Ticket owner or assignee.")
    description: str = Field(default="", description="Implementation scope or acceptance criteria.")
    notes: str = Field(default="", description="Short implementation note.")
    branch: str = Field(default="", description="Associated branch or PR hint.")


SPRINT_TITLE = "Sprint Tracker"
SPRINT_GOAL = "Keep one clear view of what we are building, what is blocked, and what is done."
SPRINT_SESSION_KEY = "sprint_owner_auth"

SPRINT_TASKS: list[SprintTask] = [
    SprintTask(
        ticket_id="SPR-001",
        title="Create the HTML sprint tracker page",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Add a repo-owned FastHTML board that can act as the current sprint memory.",
        notes="Rendered as a FastHTML page instead of a markdown note.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-002",
        title="Expose the tracker at /sprint",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Register a first-class route so the tracker is reachable from the running app.",
        notes="Adds a route so the board is easy to open from the app.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-003",
        title="Add status updates for each ticket",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Show tickets by workflow lane and keep progress counters visible.",
        notes="Track Blocked, Backlog, Ready, In Progress, Review, and Done.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-004",
        title="Link the tracker from the landing page",
        status=SprintStatus.DONE,
        owner="Codex",
        description="Make the board discoverable from the home screen.",
        notes="Make the board discoverable from the home screen.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-005",
        title="Persist sprint tickets outside source code",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description="Move ticket data into a JSON/SQLite store if we need app-editable shared memory.",
        notes="Optional follow-up after the static in-repo tracker proves useful.",
        branch="codex/sprint-html-tracker",
    ),
    SprintTask(
        ticket_id="SPR-006",
        title="Load full TARIC baseline database export",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Accept the complete TARIC Excel database package and parse all baseline tables into "
            "a normalized local staging state."
        ),
        notes="Merged in PR #213; baseline XLSX folders now stage into normalized table-level JSON.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-007",
        title="Join TARIC baseline relationship tables",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Connect duties, measure conditions, measure footnotes, legal basis, geographical "
            "areas, additional-code descriptions, certificates, declarable codes, and nomenclature."
        ),
        notes="Merged in PR #215; baseline measures now join relationship tables with diagnostics.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-008",
        title="Create TARIC daily delta downloader",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Scrape or query the official raw-data folder, detect new daily ZIPs, download them, "
            "and store immutable bronze artifacts with timestamps and checksums."
        ),
        notes="Merged in PR #214; DDS2 daily-publications ZIPs now capture into bronze with manifest-based skip detection.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-009",
        title="Replay TARIC baseline plus deltas",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Apply TARIC publication actions in order so INSERT, UPDATE, and delete-like rows "
            "produce one current normalized TARIC state."
        ),
        notes="Superseded by SPR-022, which carries the current-state replay scope.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-010",
        title="Rebuild production content from TARIC state",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Emit official_measures.json, rebuild content.db, refresh manifest counts, and "
            "generate diagnostics from the normalized TARIC baseline plus replayed deltas."
        ),
        notes="This is the point where TARIC coverage becomes authoritative in runtime.",
        branch="codex/taric-production-content",
    ),
    SprintTask(
        ticket_id="SPR-011",
        title="Build optional Origin vector index",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Choose OpenAI or Ollama embeddings, generate the Chroma sidecar index, update "
            "manifest vector metadata, and verify runtime fallback when vectors are absent."
        ),
        notes="SQLite exact plus FTS already works; vector search remains optional.",
        branch="codex/origin-vector-index",
    ),
    SprintTask(
        ticket_id="SPR-012",
        title="Expand official origin treaty coverage",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Add official-source ingestion for remaining agreements such as EU-Korea, "
            "Switzerland/EFTA, Turkey, Singapore, Vietnam, and GSP variants."
        ),
        notes="Superseded by SPR-027, which carries the active treaty-coverage expansion scope.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-013",
        title="Triage UK-EU duplicate PSR warnings",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Decide how original TCA rules and Annex 3 update rows should coexist, then "
            "suppress or resolve expected duplicate range diagnostics without losing citations."
        ),
        notes="Superseded by SPR-028, merged in PR #217 with validity-aware PSR diagnostics.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-014",
        title="Manual Chat and Batch regulatory smoke test",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Run representative product and document flows to verify origin citations, TARIC "
            "warnings, coverage banners, exports, and audit lineage in the UI."
        ),
        notes="Merged in PR #215; structured manual smoke-test pack is tracked under verification.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-015",
        title="Clean test-suite noise",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Remove classifier destructor logging errors after pytest closes streams and address "
            "Pydantic deprecation warnings around model_fields access."
        ),
        notes="Merged in PR #219; destructor cleanup and Pydantic warning noise have focused regressions.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-016",
        title="Protect TARIC official measures worktree",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Preserve the uncommitted work in C:/Users/vikto/Desktop/Taric/"
            "taric-official-measures-v2 before cleanup or branch deletion."
        ),
        notes=(
            "Merged in PR #215; protected as stash 5f29133f53ea36c5befb719a098245100da06867 "
            "and recorded under verification."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-017",
        title="Merge protected TARIC review-field metadata",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Port the taric-official-measures-v2 review-field metadata changes onto "
            "current master, run focused TARIC measure tests, and commit once green."
        ),
        notes=(
            "Merged in PR #221; review-field metadata tags manufacturer, additional-code, quota, "
            "licence/proof, manual signoff, and blocked-measure requirements."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-018",
        title="Retire merged local worktrees safely",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Confirm merged worktrees are contained in master, record their status, "
            "and remove only after preserving branches and any local edits."
        ),
        notes=(
            "Completed during worktree cleanup; stale local and remote ticket branches "
            "were removed after preserving active TARIC review-field work."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-019",
        title="Create a worktree protection checklist",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Add a repeatable checklist or script that reports worktree path, branch, "
            "dirty status, upstream, commits ahead/behind master, untracked files, "
            "and whether the branch is already contained in master."
        ),
        notes="Merged in PR #218; read-only worktree protection CLI reports cleanup risk in Markdown or JSON.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-020",
        title="Run manual end-to-end compliance smoke tests",
        status=SprintStatus.REVIEW,
        owner="Codex",
        description=(
            "Exercise chat and batch flows with representative electronics, textiles, "
            "steel, wine, beef, and battery scenarios; record wording, citations, "
            "origin warnings, regulatory risks, review gates, exports, and lineage."
        ),
        notes=(
            "Structured smoke-test manifest and runbook are under verification; "
            "pending an actual dated UI run before marking Done."
        ),
        branch="ticket-SPR-020",
    ),
    SprintTask(
        ticket_id="SPR-021",
        title="Authoritative TARIC relationship joins",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Complete relationship joins across goods nomenclature, measures, "
            "measure conditions, footnotes, certificates, regulations, geographical "
            "areas, additional codes, quota order numbers, and declarability."
        ),
        notes=(
            "Merged in PR #226; implemented canonical TARIC XLSX joins for goods nomenclature, "
            "declarability, geographical areas, conditions, footnotes, "
            "certificates, regulations, additional codes, and quotas."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-022",
        title="Replay TARIC daily deltas into current state",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Apply daily TARIC publication actions in chronological order on top of "
            "the baseline so INSERT, UPDATE, end-date, and delete-like rows produce "
            "one queryable current-state content bundle."
        ),
        notes="Daily ZIPs are patches; without replay the runtime cannot claim current TARIC authority.",
        branch="codex/taric-delta-current-state",
    ),
    SprintTask(
        ticket_id="SPR-023",
        title="Production TARIC diagnostics dashboard",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Expose production diagnostics for TARIC measure counts, origin-country "
            "coverage, ADD/CVD coverage, quota coverage, licence/proof coverage, "
            "additional-code coverage, validity dates, OJ references, and blocking gaps."
        ),
        notes="The current diagnostics show many zero-coverage fields; make this visible before users rely on the data.",
        branch="codex/taric-diagnostics-dashboard",
    ),
    SprintTask(
        ticket_id="SPR-024",
        title="Declaration measure risk matrix",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Map official TARIC measure types into stable risk categories and review "
            "controls: ADD/CVD, quotas, suspensions, prohibitions, restrictions, "
            "licences, certificates, surveillance, additional codes, and manual signoff."
        ),
        notes=(
            "Merged in PR #227; implemented shared TARIC risk matrix with stable categories, review "
            "controls, blocker severity, and duty-service/normalizer wiring."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-025",
        title="Rules-of-origin deterministic evaluator",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Add a deterministic evaluator for common PSR forms: wholly obtained, "
            "CTH, CTSH, CC, value-added thresholds, max non-originating material, "
            "specific processing, textile rules, tolerances, cumulation, and "
            "insufficient operations."
        ),
        notes="Use RAG for citations and explanation; use deterministic checks for qualification logic wherever possible.",
        branch="codex/origin-deterministic-evaluator",
    ),
    SprintTask(
        ticket_id="SPR-026",
        title="Origin evidence-to-rule matching",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Connect BOM components, input HS codes, supplier declarations, "
            "manufacturing notes, EXW value, proof of origin, and direct transport "
            "evidence to specific PSR requirements and missing-field prompts."
        ),
        notes="Turns origin from a narrative answer into a reviewable compliance checklist.",
        branch="codex/origin-evidence-matching",
    ),
    SprintTask(
        ticket_id="SPR-027",
        title="Expand official origin treaty coverage",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Ingest official treaty articles and PSR annexes for EU-Korea, "
            "EU-Switzerland/EFTA, EU-Turkey related origin regimes, EU-Singapore, "
            "EU-Vietnam, GSP Standard, GSP+, and EBA."
        ),
        notes="Current full coverage is strongest for PEM 2023, CETA, EU-Japan, and UK-EU.",
        branch="codex/origin-treaty-coverage-expansion",
    ),
    SprintTask(
        ticket_id="SPR-028",
        title="Resolve UK-EU duplicate PSR diagnostics",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Decide how original TCA PSR rows and Annex 3 updates coexist, then "
            "deduplicate expected warnings while preserving effective dates and citations."
        ),
        notes="Merged in PR #217; validity-aware PSR revisions coexist without noisy duplicate range warnings.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-029",
        title="Origin vector index production decision",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Decide whether production should ship FTS-only, OpenAI vectors, Ollama "
            "vectors, or optional sidecar vectors; document the cost, rebuild, and "
            "fallback behavior."
        ),
        notes="Vector retrieval is optional today; exact PSR and FTS already work.",
        branch="codex/origin-vector-production-decision",
    ),
    SprintTask(
        ticket_id="SPR-030",
        title="Classification candidate comparison workbench",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Show top candidate TARIC codes side by side with hierarchy, GIR reasoning, "
            "legal notes, CN notes, BTI references, ECJ references, duty rate, and "
            "regulatory exposure before final confirmation."
        ),
        notes="Customs specialists need to verify logic, not just receive one code.",
        branch="codex/classification-candidate-workbench",
    ),
    SprintTask(
        ticket_id="SPR-031",
        title="Classification attribute schema by chapter",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Define chapter/section-specific product attributes that must be collected "
            "for reliable classification, such as material, function, composition, "
            "gender/size, power rating, alcohol strength, packaging, and intended use."
        ),
        notes=(
            "Merged in #225: typed classification attribute schema registry with "
            "curated chapter groups and classifier context checklist wiring."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-032",
        title="BTI and ECJ refresh pipeline",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Schedule or document refresh of BTI daily publications and ECJ local "
            "index data, including freshness indicators in runtime and audit exports."
        ),
        notes="Precedent value depends on freshness and source traceability.",
        branch="codex/bti-ecj-refresh-pipeline",
    ),
    SprintTask(
        ticket_id="SPR-033",
        title="Product master and decision history",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Add persistent product records with prior classifications, origin "
            "determinations, valuation notes, evidence attachments, reviewer signoff, "
            "validity dates, and change history."
        ),
        notes="This is the natural third workflow after chat investigation and batch processing.",
        branch="codex/product-master-decision-history",
    ),
    SprintTask(
        ticket_id="SPR-034",
        title="Regulatory change impact monitor",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Compare new TARIC, BTI, ECJ, CN note, and origin treaty content against "
            "stored product decisions and flag items that need re-review."
        ),
        notes="This is where a compliance product becomes sticky after initial classification.",
        branch="codex/regulatory-change-impact-monitor",
    ),
    SprintTask(
        ticket_id="SPR-035",
        title="Reusable audit evidence pack",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Generate an audit packet containing product facts, source excerpts, "
            "classification reasoning, origin qualification checks, valuation method, "
            "TARIC measures, evidence provenance, reviewer decisions, and lineage IDs."
        ),
        notes="Competitors emphasize audit trails; this app should make them inspection-ready.",
        branch="codex/audit-evidence-pack",
    ),
    SprintTask(
        ticket_id="SPR-036",
        title="Human approval and role controls",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Introduce explicit reviewer roles and approval states for prepared, "
            "reviewed, approved, blocked, superseded, and filed decisions."
        ),
        notes="AI can draft; customs responsibility remains with a human reviewer.",
        branch="codex/human-approval-controls",
    ),
    SprintTask(
        ticket_id="SPR-037",
        title="Batch review queue filters and assignments",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Add queue filters for low confidence, blocked regulatory risk, missing "
            "origin proof, missing valuation data, duplicate products, assigned owner, "
            "and approval status."
        ),
        notes="High-volume users need work management, not just a table of results.",
        branch="codex/batch-review-queue",
    ),
    SprintTask(
        ticket_id="SPR-038",
        title="Document evidence reconciliation hardening",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Improve multi-document reconciliation for invoice, packing list, "
            "certificate, supplier declaration, transport document, and BOM evidence; "
            "surface contradictions and confidence per extracted fact."
        ),
        notes="This builds on the existing document intelligence and evidence bundle foundation.",
        branch="codex/document-evidence-hardening",
    ),
    SprintTask(
        ticket_id="SPR-039",
        title="Valuation method cascade review surface",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Expose the UCC Article 70-74 cascade in the UI with required data, "
            "fallback reasons, additions, deductions, currency rate, incoterm logic, "
            "related-party checks, assists, royalties, and manual method D/E/F inputs."
        ),
        notes="Valuation is relevant, but users need a transparent calculator and missing-data workflow.",
        branch="codex/valuation-cascade-review",
    ),
    SprintTask(
        ticket_id="SPR-040",
        title="Landed cost and duty calculation confidence",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Report duty-rate source, duty expression parsing, exchange-rate source, "
            "quota assumptions, preferential vs MFN rate choice, VAT/excise exclusions, "
            "and calculation confidence."
        ),
        notes="Avoid presenting landed cost as final when regulatory or origin assumptions are unresolved.",
        branch="codex/landed-cost-confidence",
    ),
    SprintTask(
        ticket_id="SPR-041",
        title="ERP and spreadsheet import mapping",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Add import mappings for product catalog spreadsheets and common ERP item "
            "fields: SKU, part number, supplier, description, material, use, origin, "
            "value, currency, weight, and historical classification."
        ),
        notes="Adjacent GTM tools win by integrating with product masters and SAP-style workflows.",
        branch="codex/product-catalog-import-mapping",
    ),
    SprintTask(
        ticket_id="SPR-042",
        title="Declaration export roadmap",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Define export targets for CSV, Excel, audit JSON, broker handoff, XML, "
            "and future national customs declaration formats, with field completeness checks."
        ),
        notes="Batch value increases sharply when outputs are declaration-ready.",
        branch="codex/declaration-export-roadmap",
    ),
    SprintTask(
        ticket_id="SPR-043",
        title="UI design system consolidation",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Consolidate styles.css and custom.css around DESIGN.md tokens, remove "
            "legacy overlap, reduce !important usage, and create reusable components "
            "for panels, evidence cards, risk badges, accordions, and review controls."
        ),
        notes="The current design direction is right, but CSS sprawl will slow future feature work.",
        branch="codex/ui-design-system-consolidation",
    ),
    SprintTask(
        ticket_id="SPR-044",
        title="Operational landing dashboard",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Replace the simple mode picker with an operations dashboard showing "
            "open review items, blocked risks, recent decisions, content version, "
            "coverage warnings, and entry points into investigation and batch queues."
        ),
        notes="Keep the two workflows, but make the first screen useful to recurring users.",
        branch="codex/operations-dashboard",
    ),
    SprintTask(
        ticket_id="SPR-045",
        title="Source citation UX upgrade",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Standardize source cards across classification, origin, valuation, and "
            "batch with source family, citation anchor, effective date, excerpt, "
            "confidence, official URL/path, and coverage status."
        ),
        notes="Trust in customs software comes from source transparency.",
        branch="codex/source-citation-ux",
    ),
    SprintTask(
        ticket_id="SPR-046",
        title="Golden benchmark suite for customs scenarios",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Create a versioned benchmark set of representative products and documents "
            "with expected classification candidates, origin outcomes, valuation paths, "
            "risk flags, and audit outputs."
        ),
        notes="Merged in PR #216; deterministic benchmark contracts, fixture, loader, and schema tests are in master.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-047",
        title="Model-cost and latency guardrails",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Add per-workflow latency and cost estimates, cache reuse, local retrieval "
            "fallbacks, batch rate limiting visibility, and clear warnings when live "
            "web/LLM lookups are disabled."
        ),
        notes="Compliance users can tolerate review time, but they need predictable batch throughput.",
        branch="codex/model-cost-latency-guardrails",
    ),
    SprintTask(
        ticket_id="SPR-048",
        title="Security and sensitive-data logging audit",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Review logs, exports, uploads, and audit trails for API keys, company names, "
            "invoice values, supplier data, and commercially sensitive snippets; enforce "
            "INFO-level redaction."
        ),
        notes=(
            "Merged in #223: legacy logging redaction, sanitized UI traceback logging, "
            "and regression coverage for sensitive INFO/ERROR output."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-049",
        title="Compliance disclaimer and responsibility model",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Define product wording and UI states that make clear the assistant drafts "
            "classifications and calculations for human review, with final responsibility "
            "held by the declarant/broker."
        ),
        notes=(
            "Merged in #224: reusable advisory-draft responsibility notice across "
            "landing, chat, and batch workflows."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-050",
        title="Customer discovery validation plan",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Interview customs brokers, import compliance managers, e-commerce operators, "
            "freight forwarders, and consultants to validate the two workflows, top pain "
            "points, trust requirements, pricing signals, and must-have integrations."
        ),
        notes="Merged in PR #220; discovery plan defines personas, questions, scoring, thresholds, and synthesis outputs.",
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-051",
        title="Ideal flow step 1: declaration document intake",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Build a batch declaration intake workspace that accepts invoices, packing "
            "lists, transport documents, certificates, supplier declarations, BOMs, "
            "catalog spreadsheets, and product-master exports; store each file with "
            "checksum, source type, upload actor, job ID, and immutable evidence lineage."
        ),
        notes=(
            "Merged in PR #229; implemented declaration intake lineage for batch uploads: checksum, "
            "source type, upload actor, intake job, evidence ID, and immutable "
            "lineage JSON."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-052",
        title="Ideal flow step 2: shipment fact extraction",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Extract structured shipment, party, package, transport, invoice, currency, "
            "incoterm, country, reference-number, and goods facts into typed Pydantic "
            "models; attach confidence, page/row anchors, contradictions, and missing "
            "source warnings for every extracted declaration fact."
        ),
        notes=(
            "Competitive positioning: brokers need reviewable extraction, not a black-box "
            "document parser; every field should be traceable back to evidence."
        ),
        branch="codex/declaration-fact-extraction",
    ),
    SprintTask(
        ticket_id="SPR-053",
        title="Ideal flow step 3: normalize declaration line items",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Reconcile extracted goods rows into declaration line items with SKU, "
            "description, quantity, net/gross mass, packages, value, currency, origin, "
            "supplier, document references, duplicate detection, split/merge controls, "
            "and product-master matching."
        ),
        notes=(
            "Competitive positioning: repeated importers buy speed through line reuse, "
            "catalog matching, and fewer manual spreadsheet corrections."
        ),
        branch="codex/declaration-line-normalization",
    ),
    SprintTask(
        ticket_id="SPR-054",
        title="Ideal flow step 4: classify lines with reviewer workbench",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Run classification per normalized line, show candidate TARIC codes with "
            "GIR reasoning, chapter attributes, legal notes, BTI/ECJ context, confidence, "
            "required clarifications, and a reviewer decision record before any line can "
            "advance to declaration approval."
        ),
        notes=(
            "Competitive positioning: incumbents manage declarations; this product must "
            "win trust by making classification reasoning faster to review than doing it manually."
        ),
        branch="codex/declaration-classification-workbench",
    ),
    SprintTask(
        ticket_id="SPR-055",
        title="Ideal flow step 5: enrich lines with TARIC measures",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Fetch current TARIC measures for each approved code and country context, "
            "then surface MFN duty, preferential opportunities, ADD/CVD exposure, quotas, "
            "licences, certificates, prohibitions, restrictions, suspensions, additional "
            "codes, validity dates, and blocking review actions."
        ),
        notes=(
            "Competitive positioning: move beyond filing-form automation by warning users "
            "why a declaration may be blocked before submission."
        ),
        branch="codex/declaration-taric-enrichment",
    ),
    SprintTask(
        ticket_id="SPR-056",
        title="Ideal flow step 6: origin preference determination",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Evaluate preferential origin per line using agreement selection, source "
            "country, destination market, PSR matching, BOM inputs, supplier declarations, "
            "cumulation, direct transport, proof type, and deterministic pass/fail/missing "
            "evidence states with treaty citations."
        ),
        notes=(
            "Competitive positioning: origin should be a measurable qualification checklist, "
            "not only a generated explanation."
        ),
        branch="codex/declaration-origin-preference",
    ),
    SprintTask(
        ticket_id="SPR-057",
        title="Ideal flow step 7: valuation and duty worksheet",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Create a declaration valuation worksheet that applies the UCC Article 70-74 "
            "cascade, incoterm adjustments, assists, royalties, commissions, freight, "
            "insurance, deductions, related-party flags, ECB currency conversion, duty "
            "expressions, and reviewer overrides per line and shipment."
        ),
        notes=(
            "Competitive positioning: declaration preparation becomes valuable when duty "
            "exposure and valuation assumptions are transparent before filing."
        ),
        branch="codex/declaration-valuation-worksheet",
    ),
    SprintTask(
        ticket_id="SPR-058",
        title="Ideal flow step 8: declaration completeness resolver",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Map normalized shipment and line facts to a declaration field checklist, "
            "show missing or contradictory data, group blockers by responsible role, "
            "generate targeted follow-up questions, and prevent approval until required "
            "fields and evidence gates are satisfied or explicitly waived."
        ),
        notes=(
            "Competitive positioning: customs teams need exception management and field "
            "readiness, especially before handing work to a broker or filing system."
        ),
        branch="codex/declaration-completeness-resolver",
    ),
    SprintTask(
        ticket_id="SPR-059",
        title="Ideal flow step 9: human approval and exception queue",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Implement reviewer queues for prepared, needs-info, blocked, approved, "
            "rejected, superseded, and ready-for-export declarations; require reviewer "
            "signoff for classification, origin, valuation, TARIC measures, waivers, "
            "and final declaration readiness."
        ),
        notes=(
            "Competitive positioning: market the workflow as controlled AI-assisted "
            "preparation with customs experts in the loop, not autonomous filing."
        ),
        branch="codex/declaration-human-approval-queue",
    ),
    SprintTask(
        ticket_id="SPR-060",
        title="Ideal flow step 10: declaration-ready export",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Generate declaration-ready exports including Excel, CSV, audit JSON, broker "
            "handoff packages, EUCDM-aligned field maps, SAD/CDS-ready data shapes where "
            "applicable, and an evidence dossier with content versions, citations, reviewer "
            "decisions, and unresolved assumptions."
        ),
        notes=(
            "Competitive positioning: start with high-quality handoff packages before "
            "competing directly with certified filing systems."
        ),
        branch="codex/declaration-ready-export",
    ),
    SprintTask(
        ticket_id="SPR-061",
        title="Ideal flow step 11: filing handoff adapters",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Design connector boundaries for broker software, customs declaration systems, "
            "ERP exports, and future national filing APIs; support outbound payloads, "
            "submission status import, broker comments, correction loops, and filed-reference "
            "capture without making direct filing a launch dependency."
        ),
        notes=(
            "Competitive positioning: wedge into existing broker/importer operations as "
            "the preparation and audit layer, then expand toward integrations."
        ),
        branch="codex/declaration-filing-handoff-adapters",
    ),
    SprintTask(
        ticket_id="SPR-062",
        title="Competitive positioning pilot package",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Package the declaration workflow for pilot customers with ideal ICPs, sample "
            "document sets, benchmark scenarios, success metrics, pricing hypotheses, "
            "liability language, broker/importer handoff expectations, and a demo path "
            "that proves time saved, error reduction, and audit readiness."
        ),
        notes=(
            "Target small and mid-sized EU/UK brokers, importers with repeated SKUs, "
            "freight-forwarder customs desks, and trade-compliance consultants before "
            "large SAP GTS-heavy enterprises."
        ),
        branch="codex/competitive-positioning-pilot",
    ),
    SprintTask(
        ticket_id="SPR-063",
        title="Observability module foundation",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Create src/customs_assistant/observability/ with typed event models, trace "
            "IDs, job IDs, document IDs, line IDs, correlation IDs, structured logging, "
            "redaction helpers, metrics counters, duration timers, health probes, and "
            "configuration via get_config() for local and remote deployments."
        ),
        notes=(
            "Merged in PR #215; foundation module now covers redaction, structured events, metrics, "
            "timers, health probes, and config-backed settings."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-064",
        title="Step-level telemetry for declaration workflow",
        status=SprintStatus.DONE,
        owner="Codex",
        description=(
            "Instrument ideal-flow steps 1-11 with start, success, retry, fallback, "
            "blocked, human-review, export, and failure events; record LLM provider, "
            "model family, retrieval source counts, TARIC content version, confidence "
            "bands, latency, token/cost estimates, and exception class per step."
        ),
        notes=(
            "Merged in PR #228; implemented typed declaration step telemetry helpers with safe metadata redaction, "
            "token/cost preservation, counters, duration observations, and focused tests."
        ),
        branch="master",
    ),
    SprintTask(
        ticket_id="SPR-065",
        title="Remote operations dashboard and alerts",
        status=SprintStatus.BACKLOG,
        owner="Codex",
        description=(
            "Add an authenticated operations view for remote deployments showing live "
            "batch jobs, step progress, queue depth, error rates, blocked declarations, "
            "content bundle version, stale-data warnings, worker health, last heartbeat, "
            "and alert hooks for failed or stuck declaration steps."
        ),
        notes=(
            "Competitive positioning: reliability and transparent support operations are "
            "part of the product, especially for brokers using the tool daily."
        ),
        branch="codex/remote-operations-dashboard",
    ),
]


def sprint_owner_password() -> str:
    """Return the configured sprint owner password.

    Returns:
        The dedicated sprint password, falling back to the admin password when
        a dedicated value is not configured.
    """

    return os.getenv("CUSTOMS_SPRINT_PASSWORD") or os.getenv("CUSTOMS_ADMIN_PASSWORD", "")


def sprint_is_authorized(session: object) -> bool:
    """Return whether the current session may view the sprint board.

    Args:
        session: FastHTML/Starlette session mapping.

    Returns:
        ``True`` when the session has sprint-owner or existing admin auth.
    """

    if not isinstance(session, dict):
        return False
    return bool(session.get(SPRINT_SESSION_KEY) or session.get("admin_auth"))


def verify_sprint_password(password: object) -> bool:
    """Validate a submitted sprint-board password.

    Args:
        password: Password value from a submitted form.

    Returns:
        ``True`` when a password is configured and the submitted value matches.
    """

    configured = sprint_owner_password()
    if not configured or not isinstance(password, str):
        return False
    return hmac.compare_digest(password, configured)


def render_sprint_login(*, invalid: bool = False) -> object:
    """Render the owner-only sprint-board login form.

    Args:
        invalid: Whether to show an invalid-password message.

    Returns:
        A FastHTML element tree for the password gate.
    """

    return Div(
        Style(
            """
            .sprint-login-shell {
                background: #F8FAFC;
                min-height: calc(100vh - 56px);
                padding: 24px;
                display: flex;
                align-items: flex-start;
                justify-content: center;
                font-family: Inter, Segoe UI, Roboto, sans-serif;
            }
            .sprint-login-panel {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 24px;
                margin-top: 48px;
                width: 100%;
                max-width: 480px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
            }
            .sprint-login-title {
                font-size: 20px;
                font-weight: 700;
                color: #0F172A;
                margin-bottom: 8px;
            }
            .sprint-login-copy {
                color: #475569;
                font-size: 14px;
                line-height: 1.5;
                margin-bottom: 16px;
            }
            """
        ),
        Div(
            H1("Owner sprint board", cls="sprint-login-title"),
            P("Enter the owner password to view repository planning tickets.", cls="sprint-login-copy"),
            Form(
                Input(
                    type="password",
                    name="password",
                    placeholder="Owner password",
                    cls="form-control mb-3",
                    autocomplete="current-password",
                ),
                Button("Open board", type="submit", cls="btn btn-primary"),
                *(
                    [
                        P(
                            "Invalid password. Try again.",
                            cls="text-danger small mt-3 mb-0",
                        )
                    ]
                    if invalid
                    else []
                ),
                hx_post="/sprint/login",
                hx_target="#sprint-owner-content",
                hx_swap="outerHTML",
            ),
            id="sprint-owner-content",
            cls="sprint-login-panel",
        ),
        cls="sprint-login-shell",
    )


def _status_class(status: SprintStatus) -> str:
    """Return a Bootstrap-compatible badge class for a sprint status."""

    if status is SprintStatus.BLOCKED:
        return "danger"
    if status is SprintStatus.DONE:
        return "success"
    if status is SprintStatus.REVIEW:
        return "warning"
    if status is SprintStatus.IN_PROGRESS:
        return "primary"
    if status is SprintStatus.READY:
        return "info"
    return "secondary"


def _group_tasks(tasks: list[SprintTask]) -> dict[SprintStatus, list[SprintTask]]:
    """Group tasks by sprint status for board rendering."""

    grouped: dict[SprintStatus, list[SprintTask]] = {status: [] for status in SprintStatus}
    for task in tasks:
        grouped[task.status].append(task)
    return grouped


def _progress_percent(tasks: list[SprintTask]) -> int:
    """Compute the completed percentage for the sprint."""

    if not tasks:
        return 0
    done_count = sum(1 for task in tasks if task.status is SprintStatus.DONE)
    return round((done_count / len(tasks)) * 100)


def _task_card(task: SprintTask):
    """Render a single sprint task card."""

    return Div(
        Div(
            Span(task.ticket_id, cls="sprint-ticket"),
            Span(task.status.value, cls=f"badge text-bg-{_status_class(task.status)}"),
            cls="d-flex justify-content-between align-items-center gap-2 mb-2",
        ),
        H3(task.title, cls="sprint-card-title"),
        *([P(task.description, cls="sprint-card-description")] if task.description else []),
        P(task.notes, cls="sprint-card-notes"),
        Div(
            Span("Owner", cls="sprint-meta-label"),
            Span(task.owner, cls="sprint-meta-value"),
            cls="sprint-meta-row",
        ),
        Div(
            Span("Branch", cls="sprint-meta-label"),
            Span(task.branch or "TBD", cls="sprint-meta-value sprint-mono"),
            cls="sprint-meta-row",
        ),
        cls="sprint-task-card",
    )


def render_sprint_page() -> object:
    """Render the sprint tracker page.

    Returns:
        A FastHTML element tree representing the sprint board page.
    """

    grouped = _group_tasks(SPRINT_TASKS)
    progress = _progress_percent(SPRINT_TASKS)

    return Div(
        Style(
            """
            .sprint-shell {
                background: #F8FAFC;
                min-height: calc(100vh - 56px);
                padding: 24px;
                font-family: Inter, Segoe UI, Roboto, sans-serif;
                color: #0F172A;
            }
            .sprint-hero {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 24px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
            }
            .sprint-title {
                font-size: 24px;
                font-weight: 700;
                letter-spacing: -0.02em;
                margin-bottom: 8px;
            }
            .sprint-subtitle {
                color: #64748B;
                font-size: 14px;
                line-height: 1.6;
                margin: 0;
                max-width: 52rem;
            }
            .sprint-stat {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 16px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
                min-height: 100%;
            }
            .sprint-stat-label {
                font-size: 12px;
                text-transform: uppercase;
                letter-spacing: 0.04em;
                color: #64748B;
                margin-bottom: 8px;
            }
            .sprint-stat-value {
                font-size: 24px;
                font-weight: 700;
                color: #0F172A;
                margin: 0;
            }
            .sprint-progress {
                height: 8px;
                border-radius: 999px;
                background: #E2E8F0;
                overflow: hidden;
            }
            .sprint-progress-bar {
                height: 100%;
                background: #2563EB;
            }
            .sprint-column {
                background: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 16px;
                box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05);
                min-height: 100%;
            }
            .sprint-column h2 {
                font-size: 16px;
                font-weight: 600;
                margin-bottom: 16px;
                color: #0F172A;
            }
            .sprint-column-count {
                color: #64748B;
                font-size: 12px;
                margin-left: 8px;
                font-weight: 500;
            }
            .sprint-task-card {
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 16px;
                background: #F8FAFC;
            }
            .sprint-task-card + .sprint-task-card {
                margin-top: 16px;
            }
            .sprint-ticket {
                font-family: JetBrains Mono, SF Mono, monospace;
                font-size: 12px;
                font-weight: 600;
                color: #2563EB;
                background: #EFF6FF;
                border: 1px solid #BFDBFE;
                border-radius: 999px;
                padding: 4px 8px;
            }
            .sprint-card-title {
                font-size: 14px;
                font-weight: 600;
                color: #0F172A;
                margin-bottom: 8px;
                line-height: 1.4;
            }
            .sprint-card-notes {
                font-size: 14px;
                color: #334155;
                line-height: 1.5;
                margin-bottom: 16px;
            }
            .sprint-card-description {
                font-size: 13px;
                color: #475569;
                line-height: 1.5;
                margin-bottom: 8px;
            }
            .sprint-meta-row {
                display: flex;
                justify-content: space-between;
                gap: 16px;
                padding-top: 8px;
                border-top: 1px solid #E2E8F0;
                font-size: 12px;
            }
            .sprint-meta-label {
                color: #64748B;
                text-transform: uppercase;
                letter-spacing: 0.04em;
                font-weight: 600;
            }
            .sprint-meta-value {
                color: #0F172A;
                text-align: right;
            }
            .sprint-mono {
                font-family: JetBrains Mono, SF Mono, monospace;
                word-break: break-all;
            }
            .sprint-board-grid {
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
                gap: 16px;
            }
            @media (max-width: 768px) {
                .sprint-shell {
                    padding: 16px;
                }
                .sprint-hero {
                    padding: 16px;
                }
            }
            """
        ),
        Div(
            Div(
                H1(SPRINT_TITLE, cls="sprint-title"),
                P(SPRINT_GOAL, cls="sprint-subtitle"),
                cls="col-12 col-lg-8",
            ),
            Div(
                Div(
                    Div("Sprint progress", cls="sprint-stat-label"),
                    P(f"{progress}%", cls="sprint-stat-value"),
                    Div(
                        Div(cls="sprint-progress-bar", style=f"width: {progress}%"),
                        cls="sprint-progress mt-2",
                    ),
                ),
                cls="sprint-stat",
            ),
            cls="row g-3 align-items-stretch sprint-hero",
        ),
        Div(
            Div(
                Div("Sprint size", cls="sprint-stat-label"),
                P(str(len(SPRINT_TASKS)), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("Done", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.DONE])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("In progress", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.IN_PROGRESS])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("Ready", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.READY])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            Div(
                Div("Blocked", cls="sprint-stat-label"),
                P(str(len(grouped[SprintStatus.BLOCKED])), cls="sprint-stat-value"),
                cls="sprint-stat",
            ),
            cls="row g-3 mt-4",
        ),
        Div(
            *[
                Div(
                    H2(
                        status.value,
                        Span(str(len(grouped[status])), cls="sprint-column-count"),
                    ),
                    *[_task_card(task) for task in grouped[status]] or [
                        Div(
                            P(
                                "No tickets in this lane yet.",
                                cls="text-secondary mb-0",
                            ),
                            cls="sprint-task-card",
                        )
                    ],
                    cls="sprint-column",
                )
                for status in (
                    SprintStatus.BLOCKED,
                    SprintStatus.BACKLOG,
                    SprintStatus.READY,
                    SprintStatus.IN_PROGRESS,
                    SprintStatus.REVIEW,
                    SprintStatus.DONE,
                )
            ],
            cls="sprint-board-grid mt-4",
        ),
        cls="sprint-shell",
    )
