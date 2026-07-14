"""
Ollama LLM provider for local model hosting.
Supports local models via Ollama API (http://localhost:11434 by default).

Installation:
    1. Install Ollama: https://ollama.com
    2. Pull a model: `ollama pull llama3.2`
    3. Set environment: CUSTOMS_LLM_PROVIDER=ollama
                           CUSTOMS_LLM_MODEL=llama3.2

Cost: FREE (runs locally on your machine)
Quality: Varies by model - llama3.2 or qwen2.5 recommended for JSON tasks
Speed: Depends on your hardware (GPU recommended)
"""

import asyncio
import json
import logging
import os

from customs_assistant.core.llm_providers import BaseLLMProvider
from customs_assistant.core.log_safety import log_safe_event, safe_llm_response_log

logger = logging.getLogger(__name__)


class OllamaProvider(BaseLLMProvider):
    """
    Ollama API provider for local LLM inference.
    
    Recommended models for customs classification:
    - llama3.2 (3B, fast, good JSON)
    - qwen2.5 (7B, excellent JSON, multilingual)
    - phi4 (14B, high quality, slower)
    
    To use with structured output, ensure the model supports
    JSON mode or use system prompts to enforce JSON responses.
    """

    def __init__(
        self,
        model: str = "llama3.2",
        base_url: str = None,
        timeout: int = 120,
    ):
        try:
            import ollama
        except ImportError:
            raise ImportError(
                "Ollama Python client not installed. "
                "Install with: pip install ollama"
            )

        self.model = model
        self.base_url = base_url or os.getenv("OLLAMA_HOST", "http://localhost:11434")
        self.timeout = timeout

        # Initialize client with custom base URL if provided
        if base_url:
            from ollama import Client
            self.client = Client(host=self.base_url, timeout=timeout)
        else:
            import ollama as client_module
            self.client = client_module

        logger.info(f"Initialized Ollama provider with model={model}, url={self.base_url}")

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Generate response using Ollama API."""
        return await self._call_with_retry(
            self._generate_ollama, prompt, system, temperature, max_tokens, json_mode,
        )

    async def _generate_ollama(
        self,
        prompt: str,
        system: str | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> str:
        messages: list[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        options: dict = {
            "temperature": temperature,
            "num_predict": max_tokens,
        }
        format_param = "json" if json_mode else None

        def _generate():
            kwargs: dict = {
                "model": self.model,
                "messages": messages,
                "options": options,
                "stream": False,
            }
            if format_param:
                kwargs["format"] = format_param
            return self.client.chat(**kwargs)

        try:
            response = await asyncio.to_thread(_generate)
            return response["message"]["content"]
        except Exception as e:
            log_safe_event(logger, logging.ERROR, "ollama.generation_failed", error=e)
            raise

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: str | None = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Generate response with image using Ollama vision models."""
        import asyncio

        messages = []
        if system:
            messages.append({"role": "system", "content": system})

        # Ollama supports images in the message content
        messages.append({
            "role": "user",
            "content": prompt,
            "images": [image_base64]  # Ollama expects base64 string
        })

        options = {
            "temperature": temperature,
            "num_predict": 4096,
        }

        format_param = "json" if json_mode else None

        try:
            def _generate():
                kwargs = {
                    "model": self.model,
                    "messages": messages,
                    "options": options,
                    "stream": False,
                }
                if format_param:
                    kwargs["format"] = format_param
                return self.client.chat(**kwargs)

            response = await asyncio.to_thread(_generate)
            return response["message"]["content"]

        except Exception as e:
            log_safe_event(logger, logging.ERROR, "ollama.vision_generation_failed", error=e)
            raise

    async def generate_json(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> dict:
        """Generate JSON response from Ollama."""
        # Use native JSON mode if available, otherwise parse
        raw = await self.generate(
            prompt=prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
        )
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.error(
                "Ollama returned invalid JSON: %s",
                safe_llm_response_log(raw, source_id="ollama_generate_json"),
            )
            # Try to extract JSON from markdown code blocks
            import re
            json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', raw, re.DOTALL)
            if json_match:
                try:
                    return json.loads(json_match.group(1))
                except:
                    pass
            raise ValueError(
                f"Ollama returned invalid JSON: {exc}. Response content was redacted; "
                f"{safe_llm_response_log(raw, source_id='ollama_generate_json')}"
            ) from exc


def check_ollama_available(base_url: str = None) -> bool:
    """Check if Ollama server is running."""
    import urllib.request

    url = (base_url or os.getenv("OLLAMA_HOST", "http://localhost:11434")) + "/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except (TimeoutError, urllib.error.URLError):
        return False


def list_ollama_models(base_url: str = None) -> list:
    """List available Ollama models."""
    import json as json_mod
    import urllib.request

    url = (base_url or os.getenv("OLLAMA_HOST", "http://localhost:11434")) + "/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json_mod.loads(resp.read().decode())
            return [m["name"] for m in data.get("models", [])]
    except Exception as e:
        log_safe_event(logger, logging.ERROR, "ollama.model_listing_failed", error=e)
        return []
