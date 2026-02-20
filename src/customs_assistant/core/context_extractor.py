import re
from typing import Optional
from customs_assistant.core.models import SessionState, ConversationContext

class ContextExtractor:
    """Extracts context from user messages for the conversation."""

    def extract_context(self, session: SessionState, message: str) -> None:
        """Extract useful context from user message for smart suggestions."""
        msg_lower = message.lower()
        ctx = session.conversation_context
        
        # Common country patterns
        country_patterns = {
            'eu': ['eu', 'europe', 'european union'],
            'uk': ['uk', 'united kingdom', 'britain', 'england'],
            'us': ['us', 'usa', 'united states', 'america'],
            'cn': ['china', 'chinese', 'prc'],
            'vn': ['vietnam', 'vietnamese'],
            'jp': ['japan', 'japanese'],
            'kr': ['korea', 'korean', 'south korea'],
            'th': ['thailand', 'thai'],
            'my': ['malaysia', 'malaysian'],
            'in': ['india', 'indian'],
            'tw': ['taiwan', 'taiwanese'],
            'ca': ['canada', 'canadian'],
            'mx': ['mexico', 'mexican'],
            'tr': ['turkey', 'turkish', 'türkiye'],
        }
        
        for code, patterns in country_patterns.items():
            for pattern in patterns:
                if pattern in msg_lower:
                    if code not in ctx.detected_countries:
                        ctx.detected_countries.append(code)
        
        # Trade agreement patterns
        agreement_patterns = {
            'EVFTA': ['evfta', 'eu-vietnam', 'vietnam fta'],
            'EU-UK TCA': ['tca', 'eu-uk', 'brexit'],
            'CETA': ['ceta', 'eu-canada', 'canada fta'],
            'USMCA': ['usmca', 'nafta', 'us-mexico-canada'],
            'PEM': ['pem', 'pan-euro-med', 'pan-european'],
            'GSP': ['gsp', 'generalised system', 'generalized system'],
            'RCEP': ['rcep', 'regional comprehensive'],
        }
        
        for agreement, patterns in agreement_patterns.items():
            for pattern in patterns:
                if pattern in msg_lower:
                    ctx.detected_agreement = agreement
                    break

    def suggest_agreement(self, ctx: ConversationContext) -> Optional[str]:
        """Suggest a trade agreement based on detected context."""
        if ctx.detected_agreement:
            return f"Based on what you mentioned, it looks like **{ctx.detected_agreement}** might apply. Is that correct?"
        
        # Suggest based on detected countries
        if 'vn' in ctx.detected_countries and 'eu' in ctx.detected_countries:
            return "Since you mentioned Vietnam and the EU, the **EVFTA** (EU-Vietnam Free Trade Agreement) likely applies. Shall I use that?"
        if 'uk' in ctx.detected_countries and 'eu' in ctx.detected_countries:
            return "Since you mentioned the UK and EU, the **EU-UK Trade and Cooperation Agreement (TCA)** applies. Shall I use that?"
        if 'ca' in ctx.detected_countries and 'eu' in ctx.detected_countries:
            return "Since you mentioned Canada and the EU, **CETA** applies. Shall I use that?"
        
        return None

    def detect_agreement(self, target: Optional[str], source: Optional[str]) -> Optional[str]:
        """Detect likely trade agreement from target and source."""
        if not target or not source:
            return None
        
        target_l, source_l = target.lower(), source.lower()
        
        agreements = {
            ('eu', 'vietnam'): 'EVFTA',
            ('eu', 'uk'): 'EU-UK TCA',
            ('eu', 'canada'): 'CETA',
            ('eu', 'japan'): 'EU-Japan EPA',
            ('eu', 'korea'): 'EU-Korea FTA',
            ('eu', 'singapore'): 'EUSFTA',
            ('eu', 'turkey'): 'EU-Turkey Customs Union',
            ('uk', 'eu'): 'EU-UK TCA',
        }
        
        for (t, s), agreement in agreements.items():
            if re.search(rf'\b{t}\b', target_l) and re.search(rf'\b{s}\b', source_l):
                return agreement
        
        return None
