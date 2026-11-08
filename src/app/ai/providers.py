"""LLM providers. Every call asks for one JSON object of a given schema (a form to fill in); the caller decides the
schema, so the AI can only return the fields the code asked for."""
import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..core.config import settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
ANTHROPIC_RETRYABLE = {429, 500, 502, 503, 504, 529}
MAX_RATE_LIMIT_WAIT_SECONDS = 20

M = TypeVar("M", bound=BaseModel)


# No answer at all: a timeout, a dropped connection, or a broken TLS read (ssl.SSLError, an OSError that httpx does
# not wrap; seen live as "bad record mac"). Retried like a 5xx; after the last attempt the turn gets LLMError.
NETWORK_ERRORS = (httpx.HTTPError, OSError)


async def _network_failure(error: Exception, attempt: int, max_attempts: int) -> str:
    reason = f"network {type(error).__name__}"
    logger.warning("LLM attempt %s failed: %s %s", attempt, reason, str(error)[:200])
    if attempt < max_attempts:
        await asyncio.sleep(min(2 ** attempt, 8))
    return reason


Meter = Callable[[str, dict], Awaitable[None]]  # records each paid call: (model, usage block)


class LLMError(Exception):
    pass


class LLMNotConfigured(LLMError):
    pass


class LLMProvider(Protocol):
    async def structured(self, system: str, context: dict, history: list[dict], schema: type[M]) -> M:
        """`system` is the fixed instruction (cached), `context` the data for this turn, `history` chat messages."""
        ...


class FallbackProvider:
    """No LLM configured: every call fails, and the conversation answers with its templates and shortcuts only."""

    async def structured(self, system: str, context: dict, history: list[dict], schema: type[M]) -> M:
        raise LLMNotConfigured("no LLM configured")


JSON_REMINDER = "Tu respuesta anterior no fue un JSON válido. Respondé SOLO con el objeto JSON del formato indicado."


def _context_text(context: dict) -> str:
    return "Datos de este turno (JSON):\n" + json.dumps(context, ensure_ascii=False, default=str)


def _schema_problems(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])


class GroqProvider:
    def __init__(self, api_key: str, model: str, base_url: str = "https://api.groq.com/openai/v1",
                 http: httpx.AsyncClient | None = None, temperature: float = 0.3, max_attempts: int = 3,
                 reasoning_effort: str | None = None, fallback_model: str | None = None):
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip("/")
        self.temperature, self.max_attempts, self.reasoning_effort = temperature, max_attempts, reasoning_effort
        self.fallback_model = fallback_model if fallback_model and fallback_model != model else None
        self.http = http or httpx.AsyncClient(timeout=45)
        self.meter: Meter | None = None  # records what each answered call cost (services/usage.py)

    async def structured(self, system: str, context: dict, history: list[dict], schema: type[M]) -> M:
        if not self.api_key:
            raise LLMNotConfigured("GROQ_API_KEY is not configured")
        messages = [{"role": "system", "content": system}, {"role": "system", "content": _context_text(context)}, *history]
        last_error = "unknown"
        model = self.model
        attempt = 0
        while attempt < self.max_attempts:
            attempt += 1
            payload = {"model": model, "temperature": self.temperature, "response_format": {"type": "json_object"},
                       "messages": messages}
            if self.reasoning_effort:
                payload["reasoning_effort"] = self.reasoning_effort
            try:
                response = await self.http.post(f"{self.base_url}/chat/completions",
                                                headers={"Authorization": f"Bearer {self.api_key}"}, json=payload)
            except NETWORK_ERRORS as error:
                last_error = await _network_failure(error, attempt, self.max_attempts)
                continue
            if response.status_code == 429 and self.fallback_model and model != self.fallback_model:
                logger.warning("LLM %s over its rate limit, switching to %s", model, self.fallback_model)
                model, last_error = self.fallback_model, "groq 429"
                attempt -= 1  # switching models is not a failed attempt
                continue
            if _is_json_generation_failure(response):
                last_error = "groq 400 json_validate_failed"
                logger.warning("LLM attempt %s answered outside JSON: %s", attempt, response.text[:600].replace("\n", " "))
                messages = [*messages, {"role": "user", "content": JSON_REMINDER}]
                continue
            if response.status_code in RETRYABLE_STATUS:
                last_error = f"groq {response.status_code}"
                wait = _retry_wait(response, attempt)
                logger.warning("LLM attempt %s failed: %s, retrying in %.1fs", attempt, last_error, wait)
                if attempt < self.max_attempts:
                    await asyncio.sleep(wait)
                continue
            tool_call = _tool_call_instead_of_answer(response)
            if tool_call is not None:
                # gpt-oss models sometimes wrap the answer as a tool call; its arguments are usually the object.
                if result := _object_from_tool_call(tool_call, schema):
                    return result
                last_error = "groq 400 tool_use_failed"
                logger.warning("LLM attempt %s called a tool instead of answering: %s", attempt, str(tool_call)[:300])
                messages = [*messages, {"role": "user", "content": JSON_REMINDER}]
                continue
            if response.status_code != 200:
                raise LLMError(f"groq {response.status_code}: {response.text[:300]}")
            body = response.json()
            if self.meter:
                await self.meter(model, body.get("usage") or {})
            content = body["choices"][0]["message"].get("content") or ""
            try:
                return schema.model_validate_json(content)
            except ValidationError as error:
                last_error = "invalid object"
                problems = _schema_problems(error)
                logger.warning("LLM attempt %s returned an invalid object: %s", attempt, problems)
                messages += [{"role": "assistant", "content": content},
                             {"role": "user", "content": f"Tu respuesta no cumple el formato ({problems}). "
                                                         "Respondé solo con el JSON corregido."}]
        raise LLMError(f"no valid answer after {self.max_attempts} attempts ({last_error})")


class AnthropicProvider:
    """Claude through the Messages API. The fixed instruction is cached, so each turn pays mostly for its own data."""

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.anthropic.com",
                 http: httpx.AsyncClient | None = None, max_attempts: int = 3, max_tokens: int = 2048,
                 thinking: str = "", effort: str = ""):
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip("/")
        self.max_attempts, self.max_tokens, self.thinking = max_attempts, max_tokens, thinking
        self.effort = effort  # how hard the model thinks (output_config.effort); empty = the model's default
        self.http = http or httpx.AsyncClient(timeout=60)
        self.meter: Meter | None = None  # records what each answered call cost (services/usage.py)

    def request(self, system: str, context: dict, messages: list[dict]) -> dict:
        """The Messages API body for one call; also what goes into each request of a batch (services/judge_batch.py)."""
        # No `temperature`: current Claude models reject it.
        payload = {"model": self.model, "max_tokens": self.max_tokens,
                   "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}},
                              {"type": "text", "text": _context_text(context)}],
                   "messages": messages}
        if self.thinking:
            payload["thinking"] = {"type": self.thinking}
        if self.effort:
            payload["output_config"] = {"effort": self.effort}
        return payload

    @staticmethod
    def text_of(message: dict) -> str:
        return "".join(block.get("text", "") for block in message.get("content", []) if block.get("type") == "text")

    @property
    def headers(self) -> dict:
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}

    async def structured(self, system: str, context: dict, history: list[dict], schema: type[M]) -> M:
        if not self.api_key:
            raise LLMNotConfigured("ANTHROPIC_API_KEY is not configured")
        messages = alternate_roles(history)
        last_error = "unknown"
        for attempt in range(1, self.max_attempts + 1):
            payload = self.request(system, context, messages)
            try:
                response = await self.http.post(f"{self.base_url}/v1/messages", json=payload, headers=self.headers)
            except NETWORK_ERRORS as error:
                last_error = await _network_failure(error, attempt, self.max_attempts)
                continue
            if response.status_code in ANTHROPIC_RETRYABLE:
                last_error = f"anthropic {response.status_code}"
                wait = _retry_wait(response, attempt)
                logger.warning("LLM attempt %s failed: %s, retrying in %.1fs", attempt, last_error, wait)
                if attempt < self.max_attempts:
                    await asyncio.sleep(wait)
                continue
            if response.status_code != 200:
                raise LLMError(f"anthropic {response.status_code}: {response.text[:300]}")
            body = response.json()
            if self.meter:
                await self.meter(self.model, body.get("usage") or {})
            content = self.text_of(body)
            try:
                return schema.model_validate_json(json_object(content))
            except ValidationError as error:
                last_error = "invalid object"
                problems = _schema_problems(error)
                logger.warning("LLM attempt %s returned an invalid object: %s", attempt, problems)
                messages = [*messages, {"role": "assistant", "content": content or "(vacío)"},
                            {"role": "user", "content": f"Tu respuesta no cumple el formato ({problems}). "
                                                        "Respondé solo con el objeto JSON corregido."}]
        raise LLMError(f"no valid answer after {self.max_attempts} attempts ({last_error})")


def alternate_roles(history: list[dict]) -> list[dict]:
    """Claude needs user/assistant turns alternating and starting with the user; merge back-to-back messages."""
    merged: list[dict] = []
    for message in history:
        role = "assistant" if message.get("role") == "assistant" else "user"
        text = str(message.get("content") or "").strip() or "(vacío)"
        if merged and merged[-1]["role"] == role:
            merged[-1]["content"] += "\n" + text
        else:
            merged.append({"role": role, "content": text})
    if not merged or merged[0]["role"] != "user":
        merged.insert(0, {"role": "user", "content": "(inicio de la conversación)"})
    return merged


def json_object(text: str) -> str:
    """The JSON object inside a reply that may come wrapped in ```json fences or a stray sentence."""
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text


def _retry_wait(response: httpx.Response, attempt: int) -> float:
    """Honor retry-after (rate limits) up to a cap, so the chat still answers."""
    try:
        wait = float(response.headers.get("retry-after", ""))
    except ValueError:
        wait = 0.5 * attempt
    return min(max(wait, 0.1), MAX_RATE_LIMIT_WAIT_SECONDS)


def _tool_call_instead_of_answer(response: httpx.Response) -> dict | None:
    if response.status_code != 400:
        return None
    try:
        error = response.json().get("error", {})
    except ValueError:
        return None
    if error.get("code") != "tool_use_failed":
        return None
    try:
        call = json.loads(error.get("failed_generation") or "")
    except ValueError:
        return {}
    return call if isinstance(call, dict) else {}


def _object_from_tool_call[T: BaseModel](call: dict, schema: type[T]) -> T | None:
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if not isinstance(arguments, dict):
        return None
    try:
        return schema.model_validate(arguments)
    except ValidationError:
        return None


def _is_json_generation_failure(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    try:
        return response.json().get("error", {}).get("code") == "json_validate_failed"
    except ValueError:
        return False


def build_llm_provider() -> LLMProvider:
    if settings.llm_provider == "anthropic":
        if settings.anthropic_api_key:
            return AnthropicProvider(settings.anthropic_api_key, settings.anthropic_model, settings.anthropic_base_url,
                                     max_tokens=settings.anthropic_max_tokens, thinking=settings.anthropic_chat_thinking)
        logger.warning("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is empty; using Groq")
    if settings.llm_provider in {"groq", "anthropic"} and settings.groq_api_key:
        return GroqProvider(settings.groq_api_key, settings.llm_model, settings.groq_base_url,
                            temperature=settings.llm_temperature, reasoning_effort=settings.llm_reasoning_effort or None,
                            fallback_model=settings.llm_fallback_model or None)
    return FallbackProvider()
