"""LLM provider layer.

Every AI call in the app goes through `LLMProvider`, so the model vendor can be swapped
(Gemini today, a local model later) without touching the pipeline code.

- `embed_documents` / `embed_query` return L2-normalised vectors of EMBEDDING_DIM.
- `generate_json` asks the model for JSON that matches a Pydantic schema and returns a dict.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Protocol

from pydantic import BaseModel

from app.config import get_settings


class LLMError(RuntimeError):
    pass


class LLMProvider(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...

    def generate_json(
        self, task: str, system: str, prompt: str, schema: type[BaseModel]
    ) -> dict: ...

    def search_web(self, query: str) -> list[dict]: ...


def normalise(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def _explain(exc: Exception, model: str) -> str:
    text = str(exc)
    if "404" in text or "not found" in text.lower():
        return f"Gemini model '{model}' was not found. Set GEMINI_CHAT_MODEL / GEMINI_EMBEDDING_MODEL in .env."
    if "429" in text or "RESOURCE_EXHAUSTED" in text:
        return "Gemini rate limit reached (free tier). Wait a minute and try again."
    if "503" in text or "UNAVAILABLE" in text:
        return f"Gemini is overloaded right now (tried: {model}). Please try again in a minute."
    if "API key" in text or "401" in text or "403" in text:
        return "Gemini rejected the API key. Check GEMINI_API_KEY in .env."
    return f"Gemini request failed: {text[:300]}"


# Model routing: which model tier each task uses. Light tasks go to the fast model (cheaper,
# quicker); tasks that compare many documents or write long text go to the reasoning model.
TASK_TIER = {
    "rewrite": "fast", "rerank": "fast", "research_select": "fast",
    "answer": "standard", "document_profile": "standard",
    "report": "reasoning", "report_edit": "reasoning", "report_section": "reasoning",
    "report_section_edit": "reasoning", "report_edit_plan": "fast", "workspace_analysis": "reasoning",
    "research_plan": "reasoning", "research_synthesis": "reasoning",
}


def model_for(task: str) -> str:
    settings = get_settings()
    tier = TASK_TIER.get(task, "standard")
    if tier == "fast" and settings.gemini_fast_model:
        return settings.gemini_fast_model
    if tier == "reasoning" and settings.gemini_reasoning_model:
        return settings.gemini_reasoning_model
    return settings.gemini_chat_model


_last_model = threading.local()


def last_model() -> str | None:
    """The model that produced the last generate_json result in this thread."""
    return getattr(_last_model, "name", None)


class GeminiProvider:
    """Google Gemini API (embeddings + structured JSON generation)."""

    def __init__(self) -> None:
        from google import genai  # imported lazily so tests don't need the SDK configured

        settings = get_settings()
        if not settings.gemini_api_key:
            raise LLMError("GEMINI_API_KEY is not set. Add it to your .env file.")
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._settings = settings

    def _embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        from google.genai import types

        vectors: list[list[float]] = []
        for start in range(0, len(texts), 100):  # API batch limit
            batch = texts[start : start + 100]
            for attempt in range(self._settings.gemini_max_retries + 1):
                try:
                    result = self._client.models.embed_content(
                        model=self._settings.gemini_embedding_model,
                        contents=batch,
                        config=types.EmbedContentConfig(
                            task_type=task_type,
                            output_dimensionality=self._settings.embedding_dim,
                        ),
                    )
                    break
                except Exception as exc:  # noqa: BLE001
                    if _is_temporary(exc) and attempt < self._settings.gemini_max_retries:
                        time.sleep(2 ** attempt * 2)
                        continue
                    raise LLMError(_explain(exc, self._settings.gemini_embedding_model)) from exc
            # Reduced-dimension Gemini embeddings must be re-normalised for cosine search.
            vectors.extend(normalise(list(e.values)) for e in result.embeddings)
        return vectors

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts, "RETRIEVAL_DOCUMENT")

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], "RETRIEVAL_QUERY")[0]

    def generate_json(self, task: str, system: str, prompt: str, schema: type[BaseModel]) -> dict:
        """Generate schema-valid JSON.

        Temporary errors (503 overloaded, 429 rate limit) are retried with backoff, then the
        next model in GEMINI_FALLBACK_MODELS is tried. Other errors fail immediately.
        """
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=0.0,  # same input, same classification and answer
            response_mime_type="application/json",
            response_schema=schema,
        )
        fallbacks = [m.strip() for m in self._settings.gemini_fallback_models.split(",") if m.strip()]
        models = list(dict.fromkeys([model_for(task), self._settings.gemini_chat_model, *fallbacks]))
        last_error: Exception | None = None
        for model in models:
            for attempt in range(self._settings.gemini_max_retries + 1):
                try:
                    response = self._client.models.generate_content(
                        model=model, contents=prompt, config=config
                    )
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
                    if not _is_temporary(exc):
                        if _is_not_found(exc) and model != models[-1]:
                            break  # model name not available: try the next one
                        raise LLMError(_explain(exc, model)) from exc
                    if attempt < self._settings.gemini_max_retries:
                        time.sleep(2 ** attempt * 2)  # 2s, 4s
                    continue
                text = response.text or ""
                try:
                    result = schema.model_validate_json(text).model_dump()
                    _last_model.name = model
                    return result
                except Exception as exc:  # noqa: BLE001
                    raise LLMError(f"Model returned invalid JSON for {task}: {text[:300]}") from exc
        raise LLMError(_explain(last_error, ", ".join(models)) if last_error else "Gemini request failed")

    def search_web(self, query: str) -> list[dict]:
        """Google Search grounding: the web pages Gemini used to answer the query.

        Only used when RESEARCH_WEB_SEARCH=gemini; grounding can be billed beyond the free
        allowance. Returned URLs are fetched by the research agent only on allowed domains.
        """
        from google.genai import types

        config = types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())])
        model = model_for("research_select")
        try:
            response = self._client.models.generate_content(
                model=model, contents=f"Find official statistics or government publications: {query}", config=config)
        except Exception as exc:  # noqa: BLE001
            raise LLMError(_explain(exc, model)) from exc
        hits = []
        for candidate in response.candidates or []:
            metadata = getattr(candidate, "grounding_metadata", None)
            for chunk in getattr(metadata, "grounding_chunks", None) or []:
                web = getattr(chunk, "web", None)
                if web and web.uri:
                    hits.append({"url": web.uri, "title": web.title or ""})
        return hits


def _is_temporary(exc: Exception) -> bool:
    text = str(exc)
    return any(code in text for code in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "500", "INTERNAL"))


def _is_not_found(exc: Exception) -> bool:
    text = str(exc)
    return "404" in text or "NOT_FOUND" in text


_TOKEN = re.compile(r"[a-z0-9]+")


class FakeProvider:
    """Deterministic offline provider for tests and demos without an API key.

    Embeddings are hashed bag-of-words vectors, so texts that share words are "similar".
    `responder(task, prompt, schema)` produces the JSON for generate_json.
    """

    def __init__(self, responder: Callable[[str, str, type[BaseModel]], dict] | None = None):
        self.dim = get_settings().embedding_dim
        self.responder = responder
        self.calls: list[tuple[str, str]] = []

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for token in _TOKEN.findall(text.lower()):
            h = int(hashlib.md5(token.encode()).hexdigest(), 16)
            vec[h % self.dim] += 1.0
        return normalise(vec) if any(vec) else [1.0 / math.sqrt(self.dim)] * self.dim

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)

    def generate_json(self, task: str, system: str, prompt: str, schema: type[BaseModel]) -> dict:
        self.calls.append((task, prompt))
        if self.responder is None:
            raise LLMError("FakeProvider has no responder configured")
        data = self.responder(task, prompt, schema)
        _last_model.name = f"fake:{model_for(task)}"
        return schema.model_validate(data).model_dump()

    web_results: list[dict] = []

    def search_web(self, query: str) -> list[dict]:
        self.calls.append(("search_web", query))
        return list(self.web_results)


_override: LLMProvider | None = None


def set_provider(provider: LLMProvider | None) -> None:
    """Used by tests to inject a FakeProvider."""
    global _override
    _override = provider
    _default_provider.cache_clear()


@lru_cache
def _default_provider() -> LLMProvider:
    name = get_settings().llm_provider.lower()
    if name == "gemini":
        return GeminiProvider()
    if name == "fake":
        return FakeProvider()
    raise LLMError(f"Unknown LLM_PROVIDER: {name}")


def get_provider() -> LLMProvider:
    return _override or _default_provider()


def dumps(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)
