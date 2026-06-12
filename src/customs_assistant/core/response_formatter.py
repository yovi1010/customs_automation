from customs_assistant.core.models import (
    AssistantResponse,
    ClassificationResult,
    ECJRuling,
    OriginResult,
    SessionStage,
    SessionState,
)


class ResponseFormatter:
    """Formats assistant responses and results for display."""

    def build_final_response(
        self,
        session: SessionState,
        duty_rate: float | None = None,
        duty_details: dict | None = None,
        origin_country: str = "",
        is_preferential: bool = False,
    ) -> AssistantResponse:
        """Build the final summary response."""
        ctx = session.conversation_context
        duty_blocked = duty_rate is None or (duty_details and duty_details.get('duty_amount') is None)

        if session.language == "bg":
            if session.valuation and duty_details and not duty_blocked:
                val = session.valuation
                msg = f"""## ✅ Пълен Митнически Анализ

### Стойност и Мита
- **Стойност на фактура:** {ctx.invoice_value:,.2f} {ctx.currency}
- **Инкотерм:** {ctx.incoterm or 'CIF'}
- **Митническа стойност:** {float(val.customs_value):,.2f} {val.currency}
- **Мито ставка:** {float(duty_rate):.2f}%
- **Сума на митото:** {float(duty_details['duty_amount']):,.2f} {duty_details['currency']}

### 💰 Обща цена на придобиване
**{float(val.customs_value) + float(duty_details['duty_amount']):,.2f} {val.currency}**

---
_Започнете нова сесия за анализ на друг продукт._
"""
            elif session.valuation and duty_blocked:
                val = session.valuation
                msg = f"""## ✅ Митнически анализ (частичен)

### Стойност
- **Стойност на фактура:** {ctx.invoice_value:,.2f} {ctx.currency}
- **Митническа стойност:** {float(val.customs_value):,.2f} {val.currency}

### ⚠️ Мито
_Данните за митото са блокирани — изисква се държава на произход или тарифната справка не успя._

---
_Започнете нова сесия за анализ на друг продукт._
"""
            else:
                msg = """## ✅ Анализът е завършен

_Започнете нова сесия за анализ на друг продукт._
"""
        else:
            if session.valuation and duty_details and not duty_blocked:
                val = session.valuation
                msg = f"""## ✅ Complete Customs Analysis

### Valuation & Duties
- **Invoice Value:** {ctx.invoice_value:,.2f} {ctx.currency}
- **Incoterm:** {ctx.incoterm or 'CIF'}
- **Customs Value:** {float(val.customs_value):,.2f} {val.currency}
- **Duty Rate:** {float(duty_rate):.2f}%
- **Duty Amount:** {float(duty_details['duty_amount']):,.2f} {duty_details['currency']}
{f"- **Source:** {origin_country}" if origin_country and origin_country != "Unknown" else ""}
### 💰 Total Landed Cost
**{float(val.customs_value) + float(duty_details['duty_amount']):,.2f} {val.currency}**

---
_Start a new session to analyze another product._
"""
            elif session.valuation and duty_blocked:
                val = session.valuation
                msg = f"""## ✅ Customs Analysis (Partial)

### Valuation
- **Invoice Value:** {ctx.invoice_value:,.2f} {ctx.currency}
- **Customs Value:** {float(val.customs_value):,.2f} {val.currency}

### ⚠️ Duties
_Duty calculation is blocked — country of origin is required or TARIC duty lookup was unavailable._

---
_Start a new session to analyze another product._
"""
            else:
                msg = """## ✅ Analysis Complete

_Start a new session to analyze another product._
"""

        return AssistantResponse(
            stage=SessionStage.COMPLETE,
            message=msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=session.valuation,
            has_new_result=bool(session.valuation),
        )

    def format_classification_result(
        self,
        result: ClassificationResult,
        ecj_rulings: list[ECJRuling],
        title: str = "Classification Result",
        language: str | None = None,
    ) -> str:
        """Format classification result for display."""
        is_bg = (language or "").lower() == "bg"
        if is_bg:
            title = {
                "Classification Result": "Резултат от класификацията",
                "Classification Revised": "Преразгледана класификация",
            }.get(title, title)
            confidence = {
                "high": "висока",
                "medium": "средна",
                "low": "ниска",
            }.get(result.confidence.value, result.confidence.value)
            labels = {
                "taric": "TARIC код",
                "description": "Официално описание по номенклатурата",
                "confidence": "Увереност",
                "facts_used": "Използвани факти",
                "missing_facts": "Липсващи факти",
                "validation": "Проверка на кандидатите",
                "reasoning": "Обосновка",
                "alternatives": "Разгледани алтернативи",
                "ecj": "Релевантни решения на СЕС",
                "read_more": "Прочети още",
                "source": "Бележка",
            }
        else:
            confidence = result.confidence.value
            labels = {
                "taric": "TARIC Code",
                "description": "Official Nomenclature Description",
                "confidence": "Confidence",
                "facts_used": "Facts Used",
                "missing_facts": "Missing Facts",
                "validation": "Candidate Validation",
                "reasoning": "Reasoning",
                "alternatives": "Alternatives Considered",
                "ecj": "Relevant ECJ Rulings",
                "read_more": "Read more",
                "source": "Note",
            }
        lines = [
            f"## {title}",
            "",
            f"**{labels['taric']}:** {result.taric_code_formatted}",
            f"**{labels['description']}:** {result.description}",
            f"**{labels['confidence']}:** {confidence}",
        ]

        fact_keys = result.fact_set_summary.get("fact_keys") if result.fact_set_summary else None
        if isinstance(fact_keys, list) and fact_keys:
            lines.append(f"**{labels['facts_used']}:** {', '.join(str(key) for key in fact_keys[:8])}")
        missing = result.clarification_blockers or result.missing_classification_attributes
        if missing:
            lines.append(f"**{labels['missing_facts']}:** {', '.join(missing)}")
        validation_decision = (
            result.candidate_validation_summary.get("decision")
            if result.candidate_validation_summary
            else None
        )
        if validation_decision:
            lines.append(f"**{labels['validation']}:** {str(validation_decision).replace('_', ' ')}")

        lines.extend(
            [
                "",
                f"### {labels['reasoning']}",
                result.reasoning,
            ]
        )

        if result.llm_description and result.llm_description.strip() != result.description.strip():
            lines.extend(
                [
                    "",
                    f"**{labels['source']}:** "
                    + (
                        "Показаното описание е официалният текст за избрания TARIC код; "
                        "формулировката на модела беше запазена само в одитните данни."
                        if is_bg
                        else "The displayed description is the official text for the selected TARIC code; "
                        "the model wording was retained only in audit data."
                    ),
                ]
            )

        if result.alternatives:
            lines.append("")
            lines.append(f"### {labels['alternatives']}")
            for alt in result.alternatives:
                lines.append(f"- {alt.code}: {alt.description} - {alt.reason_rejected}")

        if ecj_rulings:
            lines.append("")
            lines.append(f"### {labels['ecj']}")
            for ruling in ecj_rulings[:3]:  # Top 3
                lines.append(f"- **{ruling.case_number}**: {ruling.title}")
                lines.append(f"  {ruling.summary[:200]}...")
                if ruling.url:
                    lines.append(f"  [{labels['read_more']}]({ruling.url})")
        return "\n".join(lines)

    def format_origin_result(self, result: OriginResult) -> str:
        """Format origin result for display."""
        lines = [
            "## Origin Determination",
            "",
            f"**HS Code:** {result.hs_code}",
            f"**Agreement:** {result.agreement}",
            f"**Status:** {result.status.replace('_', ' ').title()}",
            f"**Confidence:** {result.confidence.value}",
            "",
            "### Explanation",
            result.explanation,
        ]

        if result.applicable_rules:
            lines.append("")
            lines.append("### Applicable Rules")
            for rule in result.applicable_rules:
                lines.append(f"- {rule.hs_range}: {rule.rule_text[:150]}...")

        if result.conditions:
            lines.append("")
            lines.append("### Conditions to Meet")
            for cond in result.conditions:
                lines.append(f"- {cond}")

        return "\n".join(lines)
