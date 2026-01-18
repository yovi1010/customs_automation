"""
Multi-provider LLM abstraction layer.
Supports OpenAI, Anthropic, and Google Gemini.
"""

import os
import json
import logging
import asyncio
from abc import ABC, abstractmethod
from typing import Optional
from dotenv import load_dotenv

from customs_assistant.core.models import LLMProvider
from customs_assistant.core.config import ModelConfig

load_dotenv()
logger = logging.getLogger(__name__)


class BaseLLMProvider(ABC):
    """Abstract base class for LLM providers."""
    
    @abstractmethod
    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> str:
        """Generate a response from the LLM."""
        pass
    
    @abstractmethod
    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Generate a response with an image input."""
        pass


class OpenAIProvider(BaseLLMProvider):
    """OpenAI API provider (GPT-4o, GPT-5-mini, etc.)."""
    
    def __init__(self, model: str = "gpt-5-mini"):
        from openai import AsyncOpenAI
        self.client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        self.model = model
    
    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        
        kwargs = {
            "model": self.model,
            "messages": messages,
            "max_completion_tokens": max_tokens,
        }
        
        # GPT-5 reasoning models don't support temperature parameter
        # They only support the default value of 1
        if "gpt-5" not in self.model.lower():
            kwargs["temperature"] = temperature
        
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        
        response = await self.client.chat.completions.create(**kwargs)
        return response.choices[0].message.content
    
    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}}
            ]
        })
        
        kwargs = {
            "model": self.model,
            "messages": messages,
            "max_completion_tokens": 4096,
        }
        
        # GPT-5 reasoning models don't support temperature
        if "gpt-5" not in self.model.lower():
            kwargs["temperature"] = temperature
        
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        
        response = await self.client.chat.completions.create(**kwargs)
        return response.choices[0].message.content


class AnthropicProvider(BaseLLMProvider):
    """Anthropic API provider (Claude)."""
    
    def __init__(self, model: str = "claude-sonnet-4-20250514"):
        from anthropic import AsyncAnthropic
        self.client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
        self.model = model
    
    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> str:
        kwargs = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system
        
        response = await self.client.messages.create(**kwargs)
        return response.content[0].text
    
    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image_base64}},
            {"type": "text", "text": prompt}
        ]
        
        kwargs = {
            "model": self.model,
            "max_tokens": 4096,
            "temperature": temperature,
            "messages": [{"role": "user", "content": content}],
        }
        if system:
            kwargs["system"] = system
        
        response = await self.client.messages.create(**kwargs)
        return response.content[0].text


class GoogleProvider(BaseLLMProvider):
    """Google Gemini API provider."""
    
    def __init__(self, model: str = "gemini-2.0-flash"):
        from google import genai
        api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        self.client = genai.Client(api_key=api_key)
        self.model = model
    
    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> str:
        from google.genai import types
        
        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=max_tokens,
        )
        if system:
            config.system_instruction = system
        if json_mode:
            config.response_mime_type = "application/json"
        
        # google-genai uses sync API; run in thread for proper async
        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.model,
            contents=prompt,
            config=config,
        )
        return response.text
    
    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        from google.genai import types
        import base64
        
        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=4096,
        )
        if system:
            config.system_instruction = system
        if json_mode:
            config.response_mime_type = "application/json"
        
        # Decode base64 to bytes for Gemini
        image_bytes = base64.b64decode(image_base64)
        
        contents = [
            types.Part.from_text(text=prompt),
            types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
        ]
        
        # google-genai uses sync API; run in thread for proper async
        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.model,
            contents=contents,
            config=config,
        )
        return response.text


class GoogleProviderWithSearch(GoogleProvider):
    """Google Gemini with Search and URL Context tools enabled."""
    
    async def generate_with_search(
        self,
        prompt: str,
        urls: list[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.1,
    ) -> tuple[str, list[dict]]:
        """Generate with Google Search and optional URL context.
        
        Returns:
            Tuple of (response_text, sources_used)
        """
        from google.genai import types
        
        tools = [types.Tool(google_search=types.GoogleSearch())]
        if urls:
            tools.append(types.Tool(url_context=types.UrlContext()))
            # Include URLs in prompt
            prompt = f"Reference these URLs if relevant: {', '.join(urls)}\n\n{prompt}"
        
        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=4096,
            tools=tools,
        )
        if system:
            config.system_instruction = system
        
        response = await asyncio.to_thread(
            self.client.models.generate_content,
            model=self.model,
            contents=prompt,
            config=config,
        )
        
        # Extract sources from grounding metadata
        sources = []
        if response.candidates and response.candidates[0].grounding_metadata:
            for chunk in response.candidates[0].grounding_metadata.grounding_chunks:
                if chunk.web:
                    sources.append({
                        "title": chunk.web.title,
                        "url": chunk.web.uri,
                    })
        
        return response.text, sources


def get_llm_provider(
    config: ModelConfig = None,
    provider: LLMProvider = None,
    model: str = None,
) -> BaseLLMProvider:
    """
    Factory function to get the configured LLM provider.
    
    Priority order:
    1. Explicit config parameter (ModelConfig object)
    2. Explicit provider/model parameters
    3. Environment variables
    4. Defaults from config.py
    """
    
    # Use explicit config if provided
    if config:
        provider = config.provider
        model = config.model
    else:
        provider = provider or LLMProvider(os.getenv("CUSTOMS_LLM_PROVIDER", "openai"))
        model = model or os.getenv("CUSTOMS_LLM_MODEL", "gpt-5-mini")
    
    match provider:
        case LLMProvider.OPENAI:
            return OpenAIProvider(model=model)
        case LLMProvider.ANTHROPIC:
            return AnthropicProvider(model=model)
        case LLMProvider.GOOGLE:
            return GoogleProvider(model=model)
        case _:
            raise ValueError(f"Unknown provider: {provider}")


def get_search_provider(config: ModelConfig = None) -> GoogleProviderWithSearch:
    """
    Get Google provider with search capabilities for ECJ lookups.
    
    Args:
        config: Optional ModelConfig. If not provided, uses environment variable
                or default "gemini-2.0-flash"
    """
    if config:
        model = config.model
    else:
        model = os.getenv("CUSTOMS_SEARCH_MODEL", "gemini-2.0-flash")
    
    return GoogleProviderWithSearch(model=model)
