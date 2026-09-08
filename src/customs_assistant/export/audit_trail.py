"""
Audit Trail Export
Generate audit-ready documentation for classification decisions.
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from customs_assistant.core.models import ClassificationResult, LegalContext

if TYPE_CHECKING:
    from collections.abc import Sequence

    from customs_assistant.classification.precedent_refresh import PrecedentFreshnessIndicator

logger = logging.getLogger(__name__)


class AuditTrailExporter:
    """Export classification decisions with legal backing."""

    @staticmethod
    def to_json(
        classification: ClassificationResult,
        legal_context: LegalContext,
        output_path: str | None = None,
        precedent_freshness: "Sequence[PrecedentFreshnessIndicator]" = (),
    ) -> str:
        """
        Export audit trail as JSON.

        Args:
            classification: Classification result
            legal_context: Legal context (BTI, ECJ, GIRs)
            output_path: Optional file path to save JSON
            precedent_freshness: Optional BTI/ECJ runtime freshness indicators

        Returns:
            JSON string
        """
        audit_data = {
            "metadata": {
                "timestamp": datetime.now().isoformat(),
                "version": "1.0",
                "system": "Customs Assistant"
            },
            "classification": {
                "decision_id": classification.decision_id,
                "taric_code": classification.taric_code,
                "confidence": classification.confidence.value,
                "reasoning": classification.reasoning,
                "alternatives": [
                    {
                        "code": alt.code,
                        "description": alt.description,
                        "reason_rejected": alt.reason_rejected
                    }
                    for alt in classification.alternatives
                ]
            },
            "product": {
                # Safe access if item is not present on classification object directly
                # but usually it's in the session. Here we rely on what's passed.
                # If classification is strictly ClassificationResult, it doesn't have 'item'.
                # We might need to adjust if we want product details here.
                "description": classification.description,
                "hs_heading": classification.taric_code[:4] if classification.taric_code else ""
            },
            "legal_references": {
                "gir_rules_applied": legal_context.gir_rules_applied,
                "cn_explanatory_notes": legal_context.cn_explanatory_notes,
                "bti_decisions": [
                    {
                        "reference": bti.bti_reference,
                        "country": bti.issuing_country,
                        "code": bti.nomenclature_code,
                        "justification": bti.classification_justification,
                        "description": bti.description_of_goods
                    }
                    for bti in legal_context.bti_decisions
                ],
                "ecj_rulings": [
                    {
                        "case_number": ecj.case_number,
                        "title": ecj.title,
                        "summary": ecj.summary,
                        "url": ecj.url
                    }
                    for ecj in legal_context.ecj_rulings
                ]
            },
            "lineage": {
                "classification": {
                    "decision_id": classification.decision_id,
                    "model_provider": classification.model_provider,
                    "model_id": classification.model_id,
                    "prompt_sha": classification.prompt_sha,
                    "context_sha": classification.context_sha,
                    "taric_version": classification.taric_version,
                    "decided_at": classification.decided_at.isoformat(),
                    "correlation_id": classification.correlation_id,
                }
            },
            "precedent_freshness": [
                indicator.model_dump(mode="json")
                for indicator in precedent_freshness
            ],
            "audit_summary": legal_context.audit_summary
        }

        json_output = json.dumps(audit_data, indent=2, ensure_ascii=False)

        if output_path:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(json_output)
            logger.info(f"Audit trail saved to: {output_path}")

        return json_output

    @staticmethod
    def _format_classification_header(classification: ClassificationResult) -> list[str]:
        return [
            "# Customs Classification Audit Trail",
            "",
            f"**Generated:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "",
            "## Classification Result",
            "",
            f"**Description:** {classification.description}",
            f"**TARIC Code:** `{classification.taric_code}`",
            f"**Confidence:** {classification.confidence.value.upper()}",
            "",
            "### Reasoning",
            "",
            classification.reasoning,
            ""
        ]

    @staticmethod
    def _format_alternatives(classification: ClassificationResult) -> list[str]:
        md_lines = []
        if classification.alternatives:
            md_lines.extend([
                "### Alternative Classifications Considered",
                ""
            ])
            for alt in classification.alternatives:
                md_lines.append(f"- **{alt.code}** ({alt.description}): {alt.reason_rejected}")
            md_lines.append("")
        return md_lines

    @staticmethod
    def _format_legal_context(
        legal_context: LegalContext,
        precedent_freshness: "Sequence[PrecedentFreshnessIndicator]" = (),
    ) -> list[str]:
        md_lines = []
        # GIR rules
        if legal_context.gir_rules_applied:
            md_lines.extend([
                "## General Interpretative Rules (GIR) Applied",
                ""
            ])
            for gir in legal_context.gir_rules_applied:
                md_lines.append(f"- {gir}")
            md_lines.append("")

        # BTI decisions
        if legal_context.bti_decisions:
            md_lines.extend([
                "## Binding Tariff Information (BTI) References",
                ""
            ])
            for bti in legal_context.bti_decisions:
                md_lines.extend([
                    f"### {bti.bti_reference} ({bti.issuing_country})",
                    "",
                    f"**Code:** {bti.nomenclature_code}",
                    "",
                    f"**Product:** {bti.description_of_goods}",
                    "",
                    f"**Justification:** {bti.classification_justification}",
                    ""
                ])

        # ECJ rulings
        if legal_context.ecj_rulings:
            md_lines.extend([
                "## European Court of Justice (ECJ) Rulings",
                ""
            ])
            for ecj in legal_context.ecj_rulings:
                md_lines.extend([
                    f"### {ecj.case_number}: {ecj.title}",
                    "",
                    ecj.summary,
                    "",
                    f"[View ruling]({ecj.url})",
                    ""
                ])

        # Audit summary
        if legal_context.audit_summary:
            md_lines.extend([
                "## Audit Summary",
                "",
                legal_context.audit_summary,
                ""
            ])
        if precedent_freshness:
            md_lines.extend([
                "## Precedent Data Freshness",
                "",
            ])
            for indicator in precedent_freshness:
                md_lines.append(f"- {indicator.audit_note()}")
            md_lines.append("")
        return md_lines

    @staticmethod
    def to_markdown(
        classification: ClassificationResult,
        legal_context: LegalContext,
        output_path: str | None = None,
        precedent_freshness: "Sequence[PrecedentFreshnessIndicator]" = (),
    ) -> str:
        """
        Export audit trail as Markdown.

        Args:
            classification: Classification result
            legal_context: Legal context
            output_path: Optional file path to save Markdown
            precedent_freshness: Optional BTI/ECJ runtime freshness indicators

        Returns:
            Markdown string
        """
        md_lines = AuditTrailExporter._format_classification_header(classification)
        md_lines.extend(AuditTrailExporter._format_alternatives(classification))
        md_lines.extend(AuditTrailExporter._format_legal_context(legal_context, precedent_freshness))

        md_output = "\n".join(md_lines)

        if output_path:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(md_output)
            logger.info(f"Audit trail saved to: {output_path}")

        return md_output
