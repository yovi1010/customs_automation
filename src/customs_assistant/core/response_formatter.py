import logging
from customs_assistant.core.models import (
    AssistantResponse, ClassificationResult, OriginResult, 
    ECJRuling, SessionState, SessionStage
)

class ResponseFormatter:
    """Formats assistant responses and results for display."""

    def build_final_response(
        self,
        session: SessionState,
        duty_rate: float = 0.0,
        duty_details: dict = None,
        origin_country: str = "",
        is_preferential: bool = False,
    ) -> AssistantResponse:
        """Build the final summary response."""
        ctx = session.conversation_context
        
        if session.language == "bg":
            if session.valuation and duty_details:
                val = session.valuation
                msg = f"""## ✅ Пълен Митнически Анализ

### Класификация
- **ТАРИК Код:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Описание:** {session.classification.description if session.classification else 'N/A'}

### Произход
- **Източник:** {ctx.source_country or origin_country}
- **Споразумение:** {ctx.trade_agreement or 'МНО (стандартни ставки)'}
- **Преференциален:** {'Да ✓' if is_preferential else 'Не'}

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
            else:
                msg = f"""## ✅ Резюме на Митнически Анализ

### Класификация
- **ТАРИК Код:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Описание:** {session.classification.description if session.classification else 'N/A'}

### Произход
{f"- **Източник:** {ctx.source_country}" if ctx.source_country else "- Не е определен"}
{f"- **Споразумение:** {ctx.trade_agreement}" if ctx.trade_agreement else ""}

---
_Започнете нова сесия за анализ на друг продукт._
"""
        else:
            if session.valuation and duty_details:
                val = session.valuation
                msg = f"""## ✅ Complete Customs Analysis

### Classification
- **TARIC Code:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Description:** {session.classification.description if session.classification else 'N/A'}

### Origin
- **Source:** {ctx.source_country or origin_country}
- **Agreement:** {ctx.trade_agreement or 'MFN (standard rates)'}
- **Preferential:** {'Yes ✓' if is_preferential else 'No'}

### Valuation & Duties
- **Invoice Value:** {ctx.invoice_value:,.2f} {ctx.currency}
- **Incoterm:** {ctx.incoterm or 'CIF'}
- **Customs Value:** {float(val.customs_value):,.2f} {val.currency}
- **Duty Rate:** {float(duty_rate):.2f}%
- **Duty Amount:** {float(duty_details['duty_amount']):,.2f} {duty_details['currency']}

### 💰 Total Landed Cost
**{float(val.customs_value) + float(duty_details['duty_amount']):,.2f} {val.currency}**

---
_Start a new session to analyze another product._
"""
            else:
                msg = f"""## ✅ Customs Analysis Summary

### Classification
- **TARIC Code:** {session.classification.taric_code_formatted if session.classification else 'N/A'}
- **Description:** {session.classification.description if session.classification else 'N/A'}

### Origin
{f"- **Source:** {ctx.source_country}" if ctx.source_country else "- Not determined"}
{f"- **Agreement:** {ctx.trade_agreement}" if ctx.trade_agreement else ""}

---
_Start a new session to analyze another product._
"""
        
        return AssistantResponse(
            stage=SessionStage.COMPLETE,
            message=msg,
            classification=session.classification,
            ecj_rulings=session.ecj_rulings,
            origin=session.origin,
            valuation=session.valuation,
        )
    
    def format_classification_result(
        self,
        result: ClassificationResult,
        ecj_rulings: list[ECJRuling],
    ) -> str:
        """Format classification result for display."""
        lines = [
            f"## Classification Result",
            f"",
            f"**TARIC Code:** {result.taric_code_formatted}",
            f"**Description:** {result.description}",
            f"**Confidence:** {result.confidence.value}",
            f"",
            f"### Reasoning",
            result.reasoning,
        ]
        
        if result.alternatives:
            lines.append("")
            lines.append("### Alternatives Considered")
            for alt in result.alternatives:
                lines.append(f"- {alt.code}: {alt.description} - {alt.reason_rejected}")
        
        if ecj_rulings:
            lines.append("")
            lines.append("### Relevant ECJ Rulings")
            for ruling in ecj_rulings[:3]:  # Top 3
                lines.append(f"- **{ruling.case_number}**: {ruling.title}")
                lines.append(f"  {ruling.summary[:200]}...")
                if ruling.url:
                    lines.append(f"  [Read more]({ruling.url})")
        
        return "\\n".join(lines)
    
    def format_origin_result(self, result: OriginResult) -> str:
        """Format origin result for display."""
        lines = [
            f"## Origin Determination",
            f"",
            f"**HS Code:** {result.hs_code}",
            f"**Agreement:** {result.agreement}",
            f"**Qualifies for Preferential Treatment:** {result.qualifies_preferential}",
            f"**Confidence:** {result.confidence.value}",
            f"",
            f"### Explanation",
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
        
        return "\\n".join(lines)
