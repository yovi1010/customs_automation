"""
Context retrieval for classification.
Loads relevant HS and CN notes based on likely chapters.
"""

import json
import logging
import re
from pathlib import Path
import asyncio
from typing import Optional, Any

logger = logging.getLogger(__name__)


class ContextEngine:
    """
    Retrieves relevant legal and explanatory notes for classification.
    Uses hierarchical retrieval - only loads notes for relevant chapters.
    """
    
    def __init__(self, data_path: str = None, llm_provider: Optional[Any] = None):
        """Initialize with path to data directory and optional LLM provider."""
        if data_path:
            self.data_path = Path(data_path)
        else:
            # Default: look in package data or parent directories
            self.data_path = self._find_data_path()
        
        self.hs_data: dict = {}
        self.cn_data: dict = {}
        self.llm_provider = llm_provider
        self._load_data()
    
    def _find_data_path(self) -> Path:
        """Find the data directory."""
        # Try several locations
        candidates = [
            Path(__file__).parent.parent / "data",
            Path(__file__).parent.parent.parent.parent / "data",
            Path("data"),
            Path("harmonized-customs/Classifier_v2_OPUS_4_5"),
        ]
        for p in candidates:
            if p.exists():
                return p
        return Path("data")  # Default
    
    def _load_data(self):
        """Load HS and CN notes from JSON files."""
        # Load HS explanatory notes
        hs_path = self.data_path / "hs_notes" / "customs_hierarchy.json"
        if not hs_path.exists():
            # Try alternate location
            hs_path = self.data_path / "HS_expl_notes" / "parser" / "customs_hierarchy.json"
        
        if hs_path.exists():
            with open(hs_path, 'r', encoding='utf-8') as f:
                self.hs_data = json.load(f)
            logger.info(f"Loaded HS notes from {hs_path}")
        else:
            logger.warning(f"HS notes not found at {hs_path}")
        
        # Load CN explanatory notes
        cn_path = self.data_path / "cn_notes" / "cn_notes_parsed.json"
        if not cn_path.exists():
            cn_path = self.data_path / "CN_expl_notes" / "cn_notes_parsed.json"
        
        if cn_path.exists():
            with open(cn_path, 'r', encoding='utf-8') as f:
                self.cn_data = json.load(f)
            logger.info(f"Loaded CN notes from {cn_path}")
        else:
            logger.warning(f"CN notes not found at {cn_path}")
    
    def get_section_notes(self) -> str:
        """Get all section-level legal notes (always relevant)."""
        if not self.hs_data:
            return ""
        
        notes = []
        for section in self.hs_data:
            if isinstance(section, dict) and "roman_id" in section:
                roman_id = section.get("roman_id", "")
                title = section.get("title", "")
                legal = section.get("legal_notes", "")
                if legal:
                    notes.append(f"Section {roman_id} ({title}):\n{legal}")
        
        return "\n\n".join(notes)
    
    def get_chapter_context(self, chapter_numbers: list[str]) -> str:
        """
        Get HS notes for specific chapters.
        
        Args:
            chapter_numbers: List of 2-digit chapter codes, e.g., ["02", "05"]
            
        Returns:
            Formatted context string with legal and explanatory notes
        """
        if not self.hs_data:
            return ""
        
        context_parts = []
        
        # Collect all chapters from sections and root level
        all_chapters_with_context = []
        for item in self.hs_data:
            if not isinstance(item, dict):
                continue
            
            chapters_to_check = []
            section_info = item.get("roman_id", "N/A")
            
            if "chapters" in item:
                chapters_to_check = item.get("chapters", [])
            elif "number" in item:
                chapters_to_check = [item]
                
            for chapter in chapters_to_check:
                if not isinstance(chapter, dict):
                    continue
                
                chapter_num = str(chapter.get("number", "")).zfill(2)
                if chapter_num not in chapter_numbers:
                    continue
                
                # Add chapter info
                part = [f"## Chapter {chapter_num}: {chapter.get('title', '')}"]
                
                # Legal notes
                if chapter.get("legal_notes"):
                    part.append(f"\n### Legal Notes\n{chapter['legal_notes']}")
                
                # Explanatory notes
                if chapter.get("explanatory_notes"):
                    part.append(f"\n### Explanatory Notes\n{chapter['explanatory_notes']}")
                
                # Headings
                headings = chapter.get("headings", [])
                if headings:
                    part.append("\n### Headings")
                    for heading in headings:
                        if not isinstance(heading, dict):
                            continue
                        code = heading.get("code", "")
                        desc = heading.get("description", "")
                        expl = heading.get("explanatory_notes", "")
                        part.append(f"\n**{code}** - {desc}")
                        if expl:
                            part.append(f"{expl[:500]}...")  # Truncate long explanations
                        
                        # Subheadings
                        for sub in heading.get("subheadings", []):
                            if isinstance(sub, dict):
                                part.append(f"  - {sub.get('code', '')}: {sub.get('description', '')}")
                
                context_parts.append("\n".join(part))
        
        return "\n\n---\n\n".join(context_parts)
    
    def get_cn_context(self, hs_code_prefix: str) -> str:
        """
        Get CN explanatory notes for a specific HS code prefix.
        
        Args:
            hs_code_prefix: 4 or 6 digit HS code prefix
            
        Returns:
            CN notes for codes matching that prefix
        """
        if not self.cn_data:
            return ""
        
        notes = []
        prefix = hs_code_prefix.replace(".", "")
        
        # CN data might be keyed by code or in a list
        if isinstance(self.cn_data, dict):
            for code, note_text in self.cn_data.items():
                if code.startswith(prefix):
                    notes.append(f"**{code}**: {note_text}")
        elif isinstance(self.cn_data, list):
            for item in self.cn_data:
                if isinstance(item, dict):
                    code = item.get("code", "")
                    if code.startswith(prefix):
                        notes.append(f"**{code}**: {item.get('text', item.get('notes', ''))}")
        
        return "\n".join(notes)
    
    def identify_likely_chapters(self, description: str) -> list[str]:
        """
        Quick heuristic to identify likely chapters from item description.
        Uses keyword matching - no LLM call needed.
        
        Args:
            description: Item description
            
        Returns:
            List of 2-digit chapter codes
        """
        description_lower = description.lower()
        
        # Keyword to chapter mapping (most common cases)
        chapter_keywords = {
            "01": ["live animal", "horse", "cattle", "pig", "sheep", "goat", "poultry"],
            "02": ["meat", "beef", "pork", "lamb", "chicken", "frozen", "fresh meat", "offal"],
            "03": ["fish", "seafood", "crustacean", "shrimp", "salmon", "tuna", "lobster"],
            "04": ["dairy", "milk", "cheese", "butter", "egg", "honey", "yogurt"],
            "05": ["animal product", "hair", "bone", "horn", "ivory", "feather"],
            "06": ["plant", "flower", "bulb", "tree", "shrub", "cutting"],
            "07": ["vegetable", "potato", "tomato", "onion", "carrot", "frozen vegetable"],
            "08": ["fruit", "nut", "citrus", "apple", "banana", "grape", "melon"],
            "09": ["coffee", "tea", "spice", "pepper", "cinnamon", "ginger"],
            "10": ["cereal", "wheat", "rice", "barley", "oat", "maize", "corn"],
            "11": ["flour", "starch", "malt", "gluten"],
            "12": ["seed", "oil seed", "soybean", "sunflower seed"],
            "13": ["lac", "gum", "resin", "vegetable sap", "pectin"],
            "14": ["plaiting material", "bamboo", "rattan", "reed", "rush", "straw"],
            "15": ["fat", "oil", "olive oil", "palm oil", "margarine"],
            "16": ["prepared meat", "sausage", "ham", "prepared fish"],
            "17": ["sugar", "confectionery", "candy", "chocolate"],
            "18": ["cocoa", "chocolate"],
            "19": ["pastry", "bread", "biscuit", "pasta", "cereal preparation"],
            "20": ["preserved vegetable", "preserved fruit", "jam", "juice"],
            "21": ["sauce", "soup", "food preparation", "yeast"],
            "22": ["beverage", "wine", "beer", "spirit", "water", "alcohol"],
            "23": ["residue", "food waste", "animal feed", "bran", "oil cake"],
            "24": ["tobacco", "cigar", "cigarette", "smoking"],
            "25": ["salt", "sulphur", "earth", "stone", "plaster", "lime", "cement", "sand", "gravel"],
            "26": ["ore", "slag", "ash"],
            "27": ["petroleum", "oil", "fuel", "coal", "gas"],
            "28": ["chemical", "inorganic"],
            "29": ["organic chemical"],
            "30": ["pharmaceutical", "medicine", "drug", "vaccine"],
            "31": ["fertilizer", "fertiliser", "nitrogen", "phosphate", "potash"],
            "32": ["tanning", "dye", "pigment", "paint", "varnish", "ink", "putty"],
            "33": ["essential oil", "perfume", "cosmetic", "toiletry", "fragrance", "shampoo", "soap"],
            "34": ["soap", "wax", "candle", "polish", "detergent", "lubricant"],
            "35": ["glue", "adhesive", "enzyme", "albuminoid", "casein", "gelatin"],
            "36": ["explosive", "match", "pyrotechnic", "firework"],
            "37": ["photographic", "film", "photographic plate"],
            "38": ["chemical product"],
            "39": ["plastic", "polymer", "resin"],
            "40": ["rubber", "tire"],
            "41": ["leather", "hide", "skin"],
            "42": ["bag", "luggage", "handbag", "wallet", "leather article"],
            "43": ["furskin", "fur", "artificial fur"],
            "44": ["wood", "timber", "plywood", "furniture wood"],
            "45": ["cork", "natural cork"],
            "46": ["basketware", "wickerwork", "plait"],
            "47": ["wood pulp", "cellulose", "recovered paper"],
            "48": ["paper", "cardboard", "paperboard"],
            "49": ["book", "newspaper", "printed"],
            "50": ["silk"],
            "51": ["wool", "animal hair"],
            "52": ["cotton"],
            "53": ["textile fiber", "flax", "hemp", "jute"],
            "54": ["synthetic fiber", "polyester", "nylon"],
            "55": ["staple fiber"],
            "56": ["wadding", "felt", "nonwoven", "twine", "cordage", "rope", "net"],
            "57": ["carpet", "rug", "floor covering"],
            "58": ["tapestry", "lace", "embroidery", "ribbon"],
            "59": ["coated fabric", "impregnated textile", "textile hose", "conveyor belt"],
            "60": ["knitted fabric", "crocheted fabric"],
            "61": ["knitted", "crocheted", "clothing", "apparel", "t-shirt", "sweater"],
            "62": ["woven", "clothing", "suit", "jacket", "trouser", "shirt", "dress"],
            "63": ["textile article", "bedding", "curtain", "towel"],
            "64": ["footwear", "shoe", "boot", "sandal"],
            "65": ["headgear", "hat", "cap"],
            "66": ["umbrella", "parasol", "walking stick"],
            "67": ["feather", "artificial flower", "human hair article"],
            "68": ["stone article", "asbestos", "mica", "concrete article", "marble", "granite"],
            "69": ["ceramic", "porcelain", "tile"],
            "70": ["glass", "glassware"],
            "71": ["jewelry", "gold", "silver", "precious", "gem", "diamond"],
            "72": ["iron", "steel"],
            "73": ["iron article", "steel article", "screw", "bolt", "pipe"],
            "74": ["copper"],
            "75": ["nickel"],
            "76": ["aluminum", "aluminium"],
            "78": ["lead"],
            "79": ["zinc"],
            "80": ["tin"],
            "81": ["tungsten", "molybdenum", "tantalum", "magnesium", "cobalt", "bismuth", "titanium", "zirconium"],
            "82": ["tool", "knife", "blade", "hand tool"],
            "83": ["metal fitting", "lock", "key"],
            "84": ["machinery", "machine", "pump", "engine", "computer", "printer"],
            "85": ["electrical", "electronic", "phone", "television", "cable", "battery"],
            "86": ["railway", "locomotive", "train"],
            "87": ["vehicle", "car", "truck", "motorcycle", "bicycle", "auto"],
            "88": ["aircraft", "airplane", "helicopter", "drone"],
            "89": ["ship", "boat", "vessel"],
            "90": ["optical", "camera", "medical instrument", "measuring"],
            "91": ["clock", "watch"],
            "92": ["musical instrument"],
            "94": ["furniture", "mattress", "lamp", "lighting", "chair", "table"],
            "95": ["toy", "game", "sport", "exercise equipment"],
            "96": ["miscellaneous", "pen", "brush", "button"],
            "97": ["art", "painting", "sculpture", "antique", "collectable", "collection piece"],
        }
        
        matched_chapters = []
        for chapter, keywords in chapter_keywords.items():
            for keyword in keywords:
                if keyword in description_lower:
                    if chapter not in matched_chapters:
                        matched_chapters.append(chapter)
                    break
        
        # Default to a broad set if nothing matches
        if not matched_chapters:
            matched_chapters = ["84", "85", "39", "73"]  # Common catch-all
        
        return matched_chapters[:5]  # Limit to 5 chapters max
    
    async def identify_chapters_via_llm(self, description: str, material: Optional[str] = None, intended_use: Optional[str] = None) -> list[str]:
        """
        Identify likely chapters using a cheap LLM call.
        Uses keyword matching as fallback if LLM is unavailable or fails.
        """
        if not hasattr(self, 'llm_provider') or not self.llm_provider:
            return self.identify_likely_chapters(description)

        prompt = f"""You are a customs classification expert. Given this product description,
return ONLY a JSON array of the 3-5 most likely HS chapters (2-digit codes).
Do not explain. Example: ["39", "73", "84"]

Product: {description}
Material: {material or 'Unknown'}
Use: {intended_use or 'Unknown'}
"""
        try:
            # Set a 3-second timeout for the LLM call to ensure we fall back quickly
            coroutine = self.llm_provider.generate(
                prompt=prompt,
                system="You are a customs classification expert. Output only JSON arrays.",
                temperature=0.0,
                max_tokens=50,
                json_mode=True
            )
            response = await asyncio.wait_for(coroutine, timeout=3.0)

            # Clean and parse response
            json_match = re.search(r'\[.*\]', response, re.DOTALL)
            if json_match:
                json_str = json_match.group(0)
            else:
                json_str = response

            chapters = json.loads(json_str)
            if isinstance(chapters, list):
                # Ensure they are valid 2-digit strings
                valid_chapters = []
                for c in chapters:
                    if isinstance(c, (str, int)):
                        c_str = str(c).zfill(2)
                        valid_chapters.append(c_str[:2])

                if valid_chapters:
                    return valid_chapters[:5]

        except Exception as e:
            logger.warning(f"LLM chapter identification failed, falling back to keywords: {e}")

        # Fallback
        return self.identify_likely_chapters(description)

    async def get_classification_context(self, description: str, material: Optional[str] = None, intended_use: Optional[str] = None) -> str:
        """
        Get complete context for classification.
        Combines section notes + relevant chapter HS notes + CN notes.
        
        Args:
            description: Item description
            material: Optional material description
            intended_use: Optional intended use description
            
        Returns:
            Complete context string for LLM classification
        """
        # Identify likely chapters
        chapters = await self.identify_chapters_via_llm(description, material, intended_use)
        logger.info(f"Identified likely chapters: {chapters}")
        
        # Build context
        parts = []
        
        # Section-level notes (brief)
        section_notes = self.get_section_notes()
        if section_notes:
            parts.append("# Section Legal Notes (Exclusions)\n" + section_notes[:3000])
        
        # Chapter-specific HS notes
        chapter_context = self.get_chapter_context(chapters)
        if chapter_context:
            parts.append("# HS Explanatory Notes\n" + chapter_context)
        
        # CN notes for refinement (6→8 digits)
        # We'll add these after initial classification when we know the heading
        
        return "\n\n---\n\n".join(parts)
    
    def get_cn_refinement_context(self, hs_code_6: str) -> str:
        """
        Get CN notes for refining 6-digit to 8-digit code.
        
        Args:
            hs_code_6: 6-digit HS code
            
        Returns:
            CN notes context for 6→8 digit refinement
        """
        cn_context = self.get_cn_context(hs_code_6[:4])  # Get all for the heading
        if cn_context:
            return f"# CN Explanatory Notes for {hs_code_6[:4]}\n{cn_context}"
        return ""
