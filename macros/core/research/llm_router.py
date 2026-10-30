"""
core/research/llm_router.py — Multi-provider resilient LLM router.

Implements Phase 5 LLM Router:
  - Primary: Google Gemini (gemini-2.0-flash / gemini-1.5-flash)
  - Secondary fallback: Groq (llama-3.3-70b-versatile)
  - Tertiary fallback: OpenRouter (meta-llama/llama-3.1-8b-instruct or similar)
  - Graceful final fallback: Neutral default (sentiment=0.0, no trade block)

Enforces:
  - Strict JSON-schema output via Pydantic model `LLMResearchOutput`.
  - HTTP 429 / rate-limit handling with exponential backoff & instant failover.
  - Zero-exception contract: Caller never crashes if an LLM is down.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from typing import Any, cast

import httpx
from pydantic import BaseModel, Field, field_validator

from config import settings

logger = logging.getLogger(__name__)


class LLMResearchOutput(BaseModel):
    """Structured research output returned by any LLM provider."""

    sentiment_score: float = Field(
        ...,
        ge=-1.0,
        le=1.0,
        description="Sentiment score bounded in [-1.0, 1.0]. Negative=bearish, positive=bullish.",
    )
    objections: list[str] = Field(
        default_factory=list,
        description="Key risks, negative catalysts, or devil's advocate counter-theses.",
    )
    key_themes: list[str] = Field(
        default_factory=list,
        description="Key market/sector themes identified from the sources.",
    )
    confidence: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="LLM's internal confidence in its qualitative assessment.",
    )

    @field_validator("sentiment_score")
    @classmethod
    def clamp_sentiment(cls, v: float) -> float:
        return max(-1.0, min(1.0, float(v)))

    @field_validator("confidence")
    @classmethod
    def clamp_confidence(cls, v: float) -> float:
        return max(0.0, min(1.0, float(v)))


def parse_structured_json(raw_text: str) -> dict[str, Any]:
    """Extract and parse JSON object from raw LLM text (handles markdown code fences)."""
    text = raw_text.strip()
    # Strip markdown code blocks ```json ... ```
    if "```" in text:
        match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
        if match:
            text = match.group(1).strip()

    # Find outermost { ... }
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]

    return cast(dict[str, Any], json.loads(text))


class LLMProvider(ABC):
    """Abstract LLM Provider."""

    name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if this provider has credentials configured."""

    @abstractmethod
    def generate_research(self, system_prompt: str, user_prompt: str) -> LLMResearchOutput:
        """Call provider and return validated structured output."""


class GeminiProvider(LLMProvider):
    """Google Gemini API provider (via REST API)."""

    name = "gemini"

    def __init__(self, api_key: str | None = None, model: str = "gemini-2.0-flash") -> None:
        key = api_key or settings.GEMINI_API_KEY.get_secret_value()
        self.api_key = key
        self.model = model
        self.endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        )

    def is_configured(self) -> bool:
        if not self.api_key:
            return False
        clean = self.api_key.strip()
        return bool(clean and len(clean) > 5 and not clean.lower().startswith("placeholder"))

    def generate_research(self, system_prompt: str, user_prompt: str) -> LLMResearchOutput:
        if not self.is_configured():
            raise ValueError("Gemini API key is not configured")

        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "response_mime_type": "application/json",
                "temperature": 0.2,
            },
        }

        url = f"{self.endpoint}?key={self.api_key}"
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(url, json=payload)
            if resp.status_code == 429:
                raise httpx.HTTPStatusError(
                    "Gemini Rate Limit (429)", request=resp.request, response=resp
                )
            resp.raise_for_status()

            data = resp.json()
            candidates = data.get("candidates", [])
            if not candidates:
                raise ValueError("No candidates returned from Gemini")

            parts = candidates[0].get("content", {}).get("parts", [])
            if not parts:
                raise ValueError("No content parts in Gemini response")

            text = parts[0].get("text", "")
            parsed = parse_structured_json(text)
            return LLMResearchOutput(**parsed)


class GroqProvider(LLMProvider):
    """Groq API provider (OpenAI-compatible endpoint)."""

    name = "groq"

    def __init__(self, api_key: str | None = None, model: str = "llama-3.3-70b-versatile") -> None:
        key = api_key or settings.GROQ_API_KEY.get_secret_value()
        self.api_key = key
        self.model = model
        self.endpoint = "https://api.groq.com/openai/v1/chat/completions"

    def is_configured(self) -> bool:
        if not self.api_key:
            return False
        clean = self.api_key.strip()
        return bool(clean and len(clean) > 5 and not clean.lower().startswith("placeholder"))

    def generate_research(self, system_prompt: str, user_prompt: str) -> LLMResearchOutput:
        if not self.is_configured():
            raise ValueError("Groq API key is not configured")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }

        with httpx.Client(timeout=10.0) as client:
            resp = client.post(self.endpoint, headers=headers, json=payload)
            if resp.status_code == 429:
                raise httpx.HTTPStatusError(
                    "Groq Rate Limit (429)", request=resp.request, response=resp
                )
            resp.raise_for_status()

            data = resp.json()
            choices = data.get("choices", [])
            if not choices:
                raise ValueError("No choices in Groq response")

            content = choices[0].get("message", {}).get("content", "")
            parsed = parse_structured_json(content)
            return LLMResearchOutput(**parsed)


class OpenRouterProvider(LLMProvider):
    """OpenRouter API provider (OpenAI-compatible fallback)."""

    name = "openrouter"

    def __init__(
        self, api_key: str | None = None, model: str = "meta-llama/llama-3.1-8b-instruct"
    ) -> None:
        key = api_key or settings.OPENROUTER_API_KEY.get_secret_value()
        self.api_key = key
        self.model = model
        self.endpoint = "https://openrouter.ai/api/v1/chat/completions"

    def is_configured(self) -> bool:
        if not self.api_key:
            return False
        clean = self.api_key.strip()
        return bool(clean and len(clean) > 5 and not clean.lower().startswith("placeholder"))

    def generate_research(self, system_prompt: str, user_prompt: str) -> LLMResearchOutput:
        if not self.is_configured():
            raise ValueError("OpenRouter API key is not configured")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://macros.trading",
            "X-Title": "Macros Paper Trading",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }

        with httpx.Client(timeout=10.0) as client:
            resp = client.post(self.endpoint, headers=headers, json=payload)
            if resp.status_code == 429:
                raise httpx.HTTPStatusError(
                    "OpenRouter Rate Limit (429)", request=resp.request, response=resp
                )
            resp.raise_for_status()

            data = resp.json()
            choices = data.get("choices", [])
            if not choices:
                raise ValueError("No choices in OpenRouter response")

            content = choices[0].get("message", {}).get("content", "")
            parsed = parse_structured_json(content)
            return LLMResearchOutput(**parsed)


class FreeLLMProvider(LLMProvider):
    """
    FreeLLM provider (OpenAI-compatible local/remote endpoint).
    Default base URL: http://127.0.0.1:3001/v1 (or host.docker.internal:3001/v1 inside Docker).
    Chat endpoint: /chat/completions
    """

    name = "freellm"

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
    ) -> None:
        key = api_key or settings.FREELLM_API_KEY.get_secret_value()
        self.api_key = key
        self.base_url = (base_url or settings.FREELLM_BASE_URL).rstrip("/")
        self.model = model or settings.FREELLM_MODEL or "auto"

    def is_configured(self) -> bool:
        if not self.api_key:
            return False
        clean = self.api_key.strip()
        return bool(clean and len(clean) > 5 and not clean.lower().startswith("placeholder"))

    def generate_research(self, system_prompt: str, user_prompt: str) -> LLMResearchOutput:
        if not self.is_configured():
            raise ValueError("FreeLLM API key is not configured")

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
        }

        # Candidate endpoints: if running inside Docker, prioritize host.docker.internal over 127.0.0.1/localhost
        candidate_urls: list[str] = []
        is_docker = os.path.exists("/.dockerenv")
        docker_host_url = (
            self.base_url.replace("127.0.0.1", "host.docker.internal").replace(
                "localhost", "host.docker.internal"
            )
            + "/chat/completions"
        )
        if is_docker:
            candidate_urls.append(docker_host_url)
        candidate_urls.append(f"{self.base_url}/chat/completions")
        if not is_docker and docker_host_url not in candidate_urls:
            candidate_urls.append(docker_host_url)

        last_err: Exception | None = None
        for endpoint in candidate_urls:
            try:
                with httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
                    resp = client.post(endpoint, headers=headers, json=payload)
                    # If response_format json_object caused 400, retry without it
                    if resp.status_code == 400 and "response_format" in payload:
                        payload_no_format = dict(payload)
                        payload_no_format.pop("response_format", None)
                        resp = client.post(endpoint, headers=headers, json=payload_no_format)

                    if resp.status_code == 429:
                        raise httpx.HTTPStatusError(
                            "FreeLLM Rate Limit (429)", request=resp.request, response=resp
                        )
                    resp.raise_for_status()

                    data = resp.json()
                    choices = data.get("choices", [])
                    if not choices:
                        raise ValueError(f"No choices in FreeLLM response: {data}")

                    content = choices[0].get("message", {}).get("content", "")
                    parsed = parse_structured_json(content)
                    return LLMResearchOutput(**parsed)
            except (httpx.ConnectError, httpx.ConnectTimeout) as conn_err:
                last_err = conn_err
                continue
            except Exception as err:
                last_err = err
                break

        if last_err:
            raise last_err
        raise RuntimeError("FreeLLM call failed")


class LLMRouter:
    """
    Orchestrates LLM research queries across Primary -> Secondary -> Tertiary providers.
    Guarantees never-failing return via Neutral fallback.
    """

    def __init__(
        self,
        providers: list[LLMProvider] | None = None,
        max_retries: int = 1,
        backoff_sec: float = 0.5,
    ) -> None:
        self.providers = (
            providers
            if providers is not None
            else [
                FreeLLMProvider(),
                GeminiProvider(),
                GroqProvider(),
                OpenRouterProvider(),
            ]
        )
        self.max_retries = max_retries
        self.backoff_sec = backoff_sec

    def analyze(self, system_prompt: str, user_prompt: str) -> tuple[LLMResearchOutput, str]:
        """
        Query providers in order.
        Returns:
            (LLMResearchOutput, provider_name_used)
        """
        for provider in self.providers:
            if not provider.is_configured():
                continue

            for attempt in range(self.max_retries + 1):
                try:
                    logger.debug("Calling LLM provider %s (attempt %d)", provider.name, attempt + 1)
                    output = provider.generate_research(system_prompt, user_prompt)
                    return output, provider.name
                except Exception as exc:
                    is_rate_limit = (
                        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
                    )
                    logger.warning(
                        "LLM provider %s failed (attempt %d, 429=%s): %s",
                        provider.name,
                        attempt + 1,
                        is_rate_limit,
                        exc,
                    )
                    if is_rate_limit and attempt < self.max_retries:
                        time.sleep(self.backoff_sec * (2**attempt))
                        continue
                    # On other errors or exhausted retries, break to next provider
                    break

        # Graceful neutral fallback when all providers fail or are unconfigured
        logger.info(
            "All configured LLM providers failed or none configured; applying neutral fallback"
        )
        return (
            LLMResearchOutput(
                sentiment_score=0.0,
                objections=["No external LLM available; neutral research default applied."],
                key_themes=["Offline / Fallback"],
                confidence=0.0,
            ),
            "fallback",
        )
