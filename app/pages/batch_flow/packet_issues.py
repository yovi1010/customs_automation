"""Source-backed repair cards using the canonical packet validation queue."""
from __future__ import annotations

import re
from decimal import Decimal

from fasthtml.common import A, Button, Details, Div, Form, Input, Label, P, Strong, Summary

from app.i18n import t
from app.review_issue_localization import review_issue_field_label
from customs_assistant.batch.models import BatchJob
from customs_assistant.batch.document_intelligence.models import DeclarationFact
from customs_assistant.batch.document_intelligence.review_queue import ReviewQueue, ReviewQueueItem, build_review_queue
from customs_assistant.batch.document_intelligence.review_state import project_reviewed_packet
from customs_assistant.batch.document_intelligence.validation import DocumentValidationEngine
from customs_assistant.batch.document_intelligence.packet_consistency import review_current_packet
from customs_assistant.batch.document_intelligence.fact_resolution import reviewed_fact_selections
from customs_assistant.core.observations import ExactCustomsNumber


def normalize_repair_value(field: str, value: str) -> str:
    """Validate count/mass edits and retain exact numbers, with masses in kg."""
    leaf = field.rsplit(".", 1)[-1]
    if leaf not in {"package_count", "net_mass", "gross_mass", "net_weight", "gross_weight", "quantity", "line_value", "unit_price"}:
        return value.strip()
    mass = leaf in {"net_mass", "gross_mass", "net_weight", "gross_weight"}
    token = value.strip()
    factor = Decimal(1)
    if mass:
        match = re.search(r"\s*(kg|kgs|g|t|tonnes?|lbs?)$", token, re.I)
        if match:
            unit = match.group(1).lower()
            factor = Decimal("0.001") if unit == "g" else Decimal("1000") if unit in {"t", "tonne", "tonnes"} else Decimal("0.45359237") if unit in {"lb", "lbs"} else Decimal(1)
            token = token[:match.start()].strip()
    exact = ExactCustomsNumber.parse(token, locale=None)
    number = exact.value
    if number is None or not number.is_finite() or number < 0:
        raise ValueError("invalid_number")
    if leaf == "package_count" and number != number.to_integral_value():
        raise ValueError("invalid_package_count")
    return format(number * factor, "f")


def current_review_queue(job: BatchJob) -> ReviewQueue:
    """Rebuild derived questions from cached, reviewed evidence without API calls."""
    if getattr(job, "document_bundle", None) is None:
        return ReviewQueue()
    ledger = job.packet_snapshot_ledger
    snapshot = ledger.current_snapshot if ledger and ledger.snapshots else None
    bundle = project_reviewed_packet(job.document_bundle, snapshot) if snapshot else job.document_bundle.model_copy(deep=True)
    consistency = review_current_packet(bundle, job.packet_consistency_report, evidence_changed=bool(snapshot and snapshot.revision))
    report = DocumentValidationEngine().validate(bundle, packet_consistency_report=consistency,
        selected_values=reviewed_fact_selections(job.packet_review_command_log, snapshot))
    queue = build_review_queue(report)
    rich = {item.issue_id: item for item in build_review_queue(packet_consistency_report=consistency).items}
    queue.items = [item.model_copy(update={
        "field_keys": rich[item.issue_id].field_keys,
        "source_references": rich[item.issue_id].source_references,
        "evidence_snippets": rich[item.issue_id].evidence_snippets,
    }) if item.issue_id in rich else item for item in queue.items]
    return queue


def repair_issues(job: BatchJob) -> list[ReviewQueueItem]:
    """Return actionable package questions and proposed-fact confirmations."""
    seen: dict[str, int] = {}
    result: list[ReviewQueueItem] = []
    for issue in current_review_queue(job).items:
        if issue.status != "open" or issue.severity == "info":
            continue
        if not issue.confirmation_id and not (issue.source_type == "packet_consistency" and any(key.startswith("package.") for key in issue.field_keys)):
            continue
        identity = issue.issue_id.removeprefix("packet_consistency:")
        if identity in seen:
            prior = result[seen[identity]]
            result[seen[identity]] = prior.model_copy(update={
                "field_keys": list(dict.fromkeys([*prior.field_keys, *issue.field_keys])),
                "evidence_snippets": list(dict.fromkeys([*prior.evidence_snippets, *issue.evidence_snippets])),
                "related_issue_ids": tuple(dict.fromkeys([*prior.related_issue_ids, issue.issue_id])),
            })
            continue
        seen[identity] = len(result)
        result.append(issue)
    return result


def dispute_issues(job: BatchJob) -> list[ReviewQueueItem]:
    """Supplement matrix disputes with comparable cross-document breakdowns."""
    return [issue for issue in repair_issues(job)
            if issue.issue_id.removeprefix("packet_consistency:") == "package_composition_mismatch"
            and len({ref.document for ref in issue.source_references if ref.document}) > 1]


def package_breakdown_choices(job: BatchJob, issue: ReviewQueueItem) -> dict[str, dict[str, str]]:
    """Return source choices for uniquely matched package types, without row offsets."""
    snapshot = job.packet_snapshot_ledger.current_snapshot if job.packet_snapshot_ledger and job.packet_snapshot_ledger.snapshots else None
    bundle = project_reviewed_packet(job.document_bundle, snapshot) if snapshot else job.document_bundle
    if bundle is None:
        return {}
    allowed = set(issue.field_keys)
    choices: dict[str, dict[str, str]] = {}
    kinds: dict[str, set[str]] = {}
    ambiguous: set[str] = set()
    for row in bundle.declaration_facts.packages.rows:
        key = f"package.rows[{row.row_id}].package_count"
        if key not in allowed or row.package_count is None or row.package_type is None:
            continue
        documents = {anchor.source_document for anchor in row.package_count.anchors if anchor.source_document}
        if len(documents) != 1:
            continue
        document = next(iter(documents))
        kind = str(row.package_type.value).strip().casefold().rstrip("s")
        if kind in kinds.setdefault(document, set()):
            ambiguous.add(document)
        kinds[document].add(kind)
        choices.setdefault(document, {})[kind] = normalize_repair_value("package_count", str(row.package_count.value))
    all_kinds = set().union(*kinds.values()) if kinds else set()
    return {document: counts for document, counts in sorted(choices.items())
            if document not in ambiguous and kinds[document] == all_kinds}


def _package_fact_source_rows(fact: DeclarationFact | None) -> set[tuple[str, ...]]:
    """Identify exact source rows; shared counts or document pages are not links."""
    identities: set[tuple[str, ...]] = set()
    for anchor in fact.anchors if fact else ():
        identities.update(("observation", observation) for observation in anchor.observation_ids if observation)
        source = anchor.source_document_id or anchor.source_segment_id
        if not source or anchor.page_number is None:
            continue
        prefix = (source, anchor.source_segment_id, str(anchor.page_number))
        if anchor.table_id and anchor.row_number is not None:
            identities.add((*prefix, "table", anchor.table_id, str(anchor.row_number)))
        elif anchor.line_number is not None:
            identities.add((*prefix, "line", str(anchor.line_number)))
    return identities


def apply_package_source_choice(job: BatchJob, issue: ReviewQueueItem, document: str, *, actor_id: str) -> None:
    """Record a source choice as reviewed corrections; never edit raw extraction."""
    from app.routes.batch_flow_resolution import apply_diff_value_pick
    from app.routes.batch_review_surface import append_packet_review_command
    from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType

    choices = package_breakdown_choices(job, issue)
    if document not in choices or len(choices) < 2 or job.packet_snapshot_ledger is None:
        raise ValueError("ambiguous_package_source")
    chosen = choices[document]
    snapshot = job.packet_snapshot_ledger.current_snapshot
    bundle = project_reviewed_packet(job.document_bundle, snapshot)
    linked_packages: dict[str, tuple[str, set[tuple[str, ...]]]] = {}
    corrections: dict[str, str] = {}
    for row in bundle.declaration_facts.packages.rows:
        key = f"package.rows[{row.row_id}].package_count"
        if key not in issue.field_keys or row.package_count is None or row.package_type is None:
            continue
        kind = str(row.package_type.value).strip().casefold().rstrip("s")
        count = normalize_repair_value("package_count", str(row.package_count.value))
        linked_packages[row.row_id] = (kind, _package_fact_source_rows(row.package_count))
        if chosen.get(kind) != count:
            corrections[key] = chosen[kind]
    # A source choice may propagate only through a unique source-row link.
    # Never copy a summary quantity to unrelated or multiple goods lines.
    goods = {line.line_id: line for line in bundle.declaration_facts.goods.lines}
    package_owners: dict[str, str] = {}
    row_edits: dict[str, str] = {}
    for row in snapshot.reviewed_rows:
        line = goods.get(row.line_id)
        if not row.package_count or line is None:
            continue
        identities = _package_fact_source_rows(line.package_count)
        matches = [identity for identity, (_, anchors) in linked_packages.items() if identities & anchors]
        if len(matches) > 1:
            raise ValueError("ambiguous_package_row")
        if matches:
            identity = matches[0]
            if identity in package_owners:
                raise ValueError("ambiguous_package_row")
            package_owners[identity] = row.line_id
            selected = chosen[linked_packages[identity][0]]
            count = normalize_repair_value("package_count", row.package_count)
            if count != selected:
                row_edits[row.line_id] = selected
    reason = f"package_breakdown_source_choice:{document}"
    for key, value in corrections.items():
        append_packet_review_command(job, actor_id=actor_id, expected_revision=job.packet_review_command_log.revision,
            command_type=ReviewCommandType.CORRECT_FACT, target_id=key, field_key=key, after_value=value, reason=reason)
    for line_id, value in row_edits.items():
        apply_diff_value_pick(job, field_key=f"goods-line:{line_id}:package_count", value=value, actor_id=actor_id, reason=reason)


def render_packet_repairs(job: BatchJob, *, oob: bool = False, include_confirmations: bool = False) -> object:
    """Render actionable omissions and confirmations on Diffs, with exact sources."""
    revision = job.packet_review_command_log.revision if job.packet_review_command_log else 0
    snapshot = job.packet_snapshot_ledger.current_snapshot if job.packet_snapshot_ledger and job.packet_snapshot_ledger.snapshots else None
    bundle = project_reviewed_packet(job.document_bundle, snapshot) if snapshot and job.document_bundle else job.document_bundle
    cards = []
    for issue in repair_issues(job) if include_confirmations else dispute_issues(job):
        fields = [key for key in issue.field_keys if key.startswith("package.") or key == "invoice.tax_amount"]
        fields = fields or issue.field_keys[:1]
        missing = "package_row_incomplete" in issue.issue_id
        explanation = t("flow.packet_scope_uncertain" if "scope_gap" in issue.issue_id else "flow.packet_missing_fields" if missing else "flow.packet_interpretation" if issue.confirmation_id or "package_weight_confirmation" in issue.issue_id else "flow.packet_breakdown")
        evidence = []
        sources = [(o.source_reference.document, o.source_reference.page_range, str(o.value)) for o in issue.evidence_options]
        if not sources:
            sources = [(s.document, s.page_range, "") for s in issue.source_references]
        for document, pages, value in dict.fromkeys((d, tuple(p), v) for d, p, v in sources):
            record = next((r for r in job.document_bundle.documents if document in {r.filename, r.document_id, r.segment_id}), None)
            label = f"{document.split('#pages=')[0]}" + (f" · {t('batch.review_issue_pages_label')}: {', '.join(map(str, pages))}" if pages else "")
            href = f"/batch/flow/file/{record.source_file_id}/preview?page={pages[0] if pages else 1}" if record and record.source_file_id else ""
            evidence.append(Div(A(label, href=href, hx_get=href, hx_target="#flow-modal") if href else P(label), P(value) if value else None))
        snippets = [s for s in issue.evidence_snippets if "package.row." not in s and "package_count from" not in s]
        controls = [Input(type="hidden", name="issue_id", value=issue.issue_id),
                    Input(type="hidden", name="expected_revision", value=revision)]
        if not include_confirmations:
            choices = package_breakdown_choices(job, issue)
            cards.append(Div(Strong(t("flow.package_breakdown_title")), P(t("flow.package_breakdown_question")),
                *evidence,
                Form(*controls, *(Div(P(", ".join(f"{count} {kind.upper()}" for kind, count in counts.items())),
                    Button(t("flow.package_use_source").format(document=document.split("#pages=")[0]),
                           name="source_document", value=document, type="submit", cls="flow-btn flow-btn-secondary"))
                    for document, counts in choices.items()),
                    hx_post=f"/batch/flow/{job.job_id}/diffs/repair", hx_target="#flow-diffs-body", hx_swap="outerHTML",
                    hx_disabled_elt="#flow-diffs-footer button"),
                A(t("flow.package_edit_draft"), href=f"/batch/flow/{job.job_id}/draft"),
                cls="flow-card flow-pad", data_issue_id=issue.issue_id))
            continue
        if issue.confirmation_id:
            controls += [Input(name="value", value=issue.evidence_options[0].value if issue.evidence_options else next(iter(snippets), ""), cls="flow-text", aria_label=review_issue_field_label(fields[0])),
                         Input(name="reason", required=not bool(evidence), minlength=3, maxlength=500, placeholder=t("flow.packet_source_reason"), cls="flow-text"),
                         Button(t("flow.packet_confirm"), name="action", value="confirm", cls="flow-btn flow-btn-secondary"),
                         Button(t("flow.packet_correct"), name="action", value="correct", cls="flow-btn flow-btn-secondary"),
                         Button(t("flow.packet_reject"), name="action", value="reject", cls="flow-btn flow-btn-secondary")]
        else:
            for field in fields:
                value = ""
                context = ""
                match = re.fullmatch(r"package\.rows\[(.+)\]\.(\w+)", field)
                if match and bundle:
                    row = next((r for r in bundle.declaration_facts.packages.rows if r.row_id == match[1]), None)
                    if row:
                        fact = getattr(row, match[2], None)
                        value = str(fact.value) if fact else ""
                        anchors = [a for f in row.facts() for a in f.anchors]
                        documents = list(dict.fromkeys(a.source_document for a in anchors if a.source_document))
                        context = ", ".join(documents)
                        if row.container_number:
                            context += f" · {row.container_number.value}"
                        if row.package_count and row.package_type:
                            context += f" · {row.package_count.value} {row.package_type.value}"
                label = review_issue_field_label(field)
                controls += [Label(f"{context} · {label}" if context else label),
                             Input(name=field, value=value, cls="flow-text", required=True, aria_label=f"{context} {label}".strip())]
            controls += [Button(t("flow.source_save"), name="action", value="correct", cls="flow-btn flow-btn-secondary")]
        cards.append(Div(Strong(" · ".join(dict.fromkeys(review_issue_field_label(f) for f in fields))), P(explanation),
            P(t("flow.packet_tax_reason")) if issue.confirmation_reason == "Tax evidence is not a usable amount/currency pair." else None,
            *evidence, P(t("flow.packet_source_missing")) if not evidence else None,
            *(P(s) for s in snippets) if "composition" in issue.issue_id else (),
            Details(Summary(t("flow.source_compare")), *(P(s) for s in snippets)) if snippets and "composition" not in issue.issue_id else None,
            Form(*controls, hx_post=f"/batch/flow/{job.job_id}/diffs/repair", hx_target="#flow-diffs-body", hx_swap="outerHTML"),
            cls="flow-card flow-pad", data_issue_id=issue.issue_id))
    return Div(*cards, id="flow-packet-repairs", **({"hx_swap_oob": "outerHTML"} if oob else {}))
