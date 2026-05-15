
import os
import sys
from unittest.mock import AsyncMock, patch

import pytest

# Ensure src is in path for imports
sys.path.insert(0, os.path.abspath("src"))

from customs_assistant.origin.engine import OriginEngine


@pytest.mark.asyncio
async def test_origin_engine_language():
    mock_llm = AsyncMock()
    mock_llm.generate.return_value = '{"qualifies": null, "confidence": "low", "explanation": "test", "conditions": []}'

    # Mock environment to avoid initialization errors
    with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-dummy"}):
        with patch('customs_assistant.origin.engine.get_llm_provider', return_value=mock_llm):
            engine = OriginEngine()
            try:
                await engine.query(hs_code="1234.56", question="test importing from Japan under EU-Japan EPA", language="bg")
            except Exception:
                pass

            call_args = mock_llm.generate.call_args
            assert call_args is not None
            prompt = call_args.kwargs.get('prompt', call_args.args[0] if call_args.args else "")
            assert "Respond in Bulgarian" in prompt
